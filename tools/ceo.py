#!/usr/bin/env python3
"""ceo.py — one board for the owner's Claude, Codex and Antigravity sessions.

No model is called here: everything is read from local files, so the board and the watcher cost no tokens.
The Claude command /mad-ceo runs this script, shows the result to the owner and carries the owner's answers.
"The owner" is the person the sessions work for.

  ceo.py board [--hours 12]            limits, machine load, sessions: waiting for the owner, quiet, working
  ceo.py question ID                   the whole last message of one session and the pictures it names
  ceo.py answer ID --file TEXTFILE     deliver the owner's words to that session (Codex, Antigravity); for a Claude
                                       session it prints the name to use with SendMessage
  ceo.py watch [--minutes 360]         wait without tokens; print the events and exit when something needs the owner
  ceo.py start TASK --program P        start a session on a task (P: claude, codex, agy, or auto = the program
                                       with the most unused limit); only on the owner's order
  ceo.py stop ID [--save]              stop a session now; --save asks it to save its state and end its turn
  ceo.py move ID --program P           move a session's task to another program: the old session saves and stops,
                                       then the new one starts (the watch finishes a move that has to wait)
  ceo.py delivered ID                  what the coordinator chat delivered to a session (a session checks its answer)
  ceo.py list add TASK... [--program P]   the owner's list of tasks: while it watches, the watch starts the next one when a
  ceo.py list show | remove TASK | clear  session finishes and a limit is under 85%
  ceo.py hours FROM TO                 the hours without phone alerts (00:00 to 06:00 unless changed)

ID is the first characters of a session id, or a Claude session name. Runtime files: <project>/.mad/ceo/.
"""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import argparse, glob, hashlib, json, os, re, subprocess, sys, time
from pathlib import Path

# The project is the folder above tools/ unless MAD_PROJECT names another. The workspace is the folder the sessions
# are started in and under which a session counts as this project's (default: the project; MAD_WORKSPACE for a
# folder above it that also holds worktrees). Runtime files go to <project>/.mad/ (MAD_STATE): keep it out of Git.
ROOT = Path(os.environ.get('MAD_PROJECT') or Path(__file__).resolve().parents[1])
WORKSPACE = Path(os.environ.get('MAD_WORKSPACE') or ROOT)
MAD_STATE = Path(os.environ.get('MAD_STATE') or ROOT / '.mad')
STATE = Path(os.environ.get('MAD_CEO_DIR') or MAD_STATE / 'ceo')
HOME = Path.home()
# A second Claude account: name its config folder in MAD_CLAUDE_CONFIG_DIR.
CLAUDE = Path(os.environ.get('MAD_CLAUDE_CONFIG_DIR') or os.environ.get('CLAUDE_CONFIG_DIR') or HOME / '.claude')
LABEL = os.environ.get('MAD_LABEL') or 'Mad'                     # first word of a started session's name
CODEX = Path(os.environ.get('CODEX_HOME') or HOME / '.codex')
AGY = HOME / '.gemini/antigravity-cli'
REGISTRY = Path(os.environ.get('MAD_CONTINUITY_STATE') or MAD_STATE / 'continuity') / 'sessions'
QUIET_MIN = 20                                                   # a busy session silent this long is reported
ALL = bool(os.environ.get('MAD_CEO_ALL'))                     # trials: also scratch and unbound sessions
LONG_COMMAND_MIN = 120                                           # a running command excuses silence this long
NEAR = 85                                                        # percent of a limit that is reported
PICTURE = re.compile(r'((?:/|\b)[\w.+-]+(?:/[\w.+-]+)*\.(?:png|jpe?g|webp|gif))\b', re.I)
NAMES = {'claude': 'Claude', 'codex': 'Codex', 'agy': 'Antigravity'}


def tail_lines(path, size=600_000):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2); n = f.tell(); f.seek(max(0, n - size))
            data = f.read().decode('utf-8', 'replace')
    except OSError:
        return []
    lines = data.split('\n')
    return lines[1:] if n > size else lines


def loads(line):
    try:
        return json.loads(line)
    except ValueError:
        return None


def read_json(path):
    try:
        d = loads(Path(path).read_text(errors='replace'))
    except OSError:
        d = None
    return d if isinstance(d, dict) else {}


def registry():
    """session id -> (task number, status) from the shared continuity list"""
    out = {}
    for p in glob.glob(str(REGISTRY / '*.json')):
        d = read_json(p)
        if d.get('session'):
            out[d['session']] = d
    return out


def task_names():
    names = {}
    try:
        for m in re.finditer(r'^(\d+)\. `([^`]+)`', (ROOT / 'docs/tasks/README.md').read_text(), re.M):
            names[int(m.group(1))] = m.group(2)
    except OSError:
        pass
    return names


def alive(pid):
    try:
        os.kill(int(pid), 0); return True
    except (OSError, ValueError, TypeError):
        return False


# ---------------------------------------------------------------- sessions of the three programs

DELIVERED = "The owner's answer, delivered by the coordinator chat"
NOT_OWNER = ('Another Claude session sent', '[Cross-session', '<task-notification', '[SYSTEM NOTIFICATION',
           '<system-reminder', 'Stop hook feedback', '<local-command', 'Caveat:')


def claude_last(path):
    """(the message that matters, is it a program error): the last end-of-turn message that asks the owner something and
    that the owner has not written after; otherwise the last end-of-turn message"""
    finals, pending, err = [], None, False
    for line in tail_lines(path, 3_000_000):
        r = loads(line)
        if not r or r.get('isSidechain'):
            continue
        c = (r.get('message') or {}).get('content')
        if r.get('type') == 'assistant':
            text = ' '.join(x.get('text', '') for x in c if isinstance(x, dict) and x.get('type') == 'text') \
                if isinstance(c, list) else (c or '')
            if text.strip():
                pending, err = text.strip(), bool(r.get('isApiErrorMessage'))
        elif r.get('type') == 'user':
            if isinstance(c, list) and any(isinstance(x, dict) and x.get('type') == 'tool_result' for x in c):
                pending = None                                    # the turn went on
                continue
            if pending:
                finals.append((pending, err)); pending = None
            text = c if isinstance(c, str) else ' '.join(x.get('text', '') for x in c or [] if isinstance(x, dict))
            kind = (r.get('origin') or {}).get('kind') if isinstance(r.get('origin'), dict) else None
            head = text.lstrip()
            if kind:                                              # the program marks where a message came from
                owner_wrote = kind == 'human'
            else:
                owner_wrote = not r.get('isMeta') and bool(head) and not head.startswith(NOT_OWNER) and not head.startswith('<command-name>')
            if owner_wrote or DELIVERED in text:
                finals = []                                       # the owner wrote, or an answer was delivered: answered
    if pending:
        finals.append((pending, err))
    if not finals:
        return '', False
    asking = [f for f in finals if asks(f[0])]
    marked = [f for f in asking if '?' in f[0][-700:]]            # prefer the message that holds the question itself
    return ((marked or asking)[-1][0], False) if asking and not finals[-1][1] else finals[-1]


# Linux answers questions about processes through /proc. macOS and the BSDs have no /proc: there the same questions
# go to `ps` and `lsof`, which both systems ship. PROC says which route this machine takes.
PROC = Path('/proc/self/stat').exists()


def ask(cmd, timeout=15):
    """the output of a short system command; '' when it is missing, fails or takes too long"""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=timeout,
                              stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def ps_table():
    """without /proc: [(pid, parent pid, program name, command line)] of every process"""
    names = {}
    for line in ask(['ps', '-axww', '-o', 'pid=,comm=']).splitlines():
        pid, _, comm = line.strip().partition(' ')
        if pid.isdigit():
            names[int(pid)] = os.path.basename(comm.strip())
    out = []
    for line in ask(['ps', '-axww', '-o', 'pid=,ppid=,args=']).splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out.append((int(parts[0]), int(parts[1]), names.get(int(parts[0]), ''), parts[2]))
    return out


def is_agy(name, args):
    """the Antigravity command line program, by its process name or by the first words of its command line"""
    return name == 'agy' or any(os.path.basename(w) == 'agy' for w in args.split()[:2])


def open_files(pid):
    """without /proc: (working folder, [open files]) of one process, from lsof"""
    cwd, files, kind = '', [], ''
    for line in ask(['lsof', '-w', '-a', '-p', str(int(pid)), '-Ffn']).splitlines():
        if line[:1] == 'f':
            kind = line[1:]
        elif line[:1] == 'n':
            if kind == 'cwd':
                cwd = line[1:]
            else:
                files.append(line[1:])
    return cwd, files


def command_line(pid):
    """the command line of one process; '' when it is gone or unreadable"""
    try:
        if PROC:
            return Path(f'/proc/{int(pid)}/cmdline').read_bytes().decode(errors='replace')
        return ask(['ps', '-ww', '-o', 'args=', '-p', str(int(pid))])
    except (OSError, ValueError, TypeError):
        return ''


def api_keys_in(pid):
    """API credential variables set in a running process; [] when none or unreadable"""
    keys = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')
    try:
        if PROC:
            raw = Path(f'/proc/{int(pid)}/environ').read_bytes()
            return [k for k in keys if k.encode() + b'=' in raw]
        # BSD form of ps: the environment follows the command
        text = ask(['ps', 'eww', '-o', 'command=', '-p', str(int(pid))])
        return [k for k in keys if f' {k}=' in text]
    except (OSError, ValueError, TypeError):
        return []


def running_commands():
    """pids of Claude sessions that have a tool command running now (a shell started from the session's snapshot)"""
    out = set()
    if not PROC:
        return {ppid for _, ppid, _, args in ps_table() if 'shell-snapshots' in args[:400]}
    for proc in glob.glob('/proc/[0-9]*'):
        try:
            if b'shell-snapshots' in Path(proc, 'cmdline').read_bytes()[:400]:
                out.add(int(Path(proc, 'stat').read_text().rsplit(')', 1)[1].split()[1]))    # its parent
        except (OSError, ValueError, IndexError):
            continue
    return out


def claude_sessions(reg=None):
    out, running = [], running_commands()
    for p in glob.glob(str(CLAUDE / 'sessions/*.json')):
        d = read_json(p)
        if not d.get('sessionId') or not alive(d.get('pid')) or d['sessionId'] == os.environ.get('CLAUDE_CODE_SESSION_ID'):
            continue                                              # not the coordinator chat itself
        cwd = d.get('cwd') or ''
        if not (cwd.startswith(str(WORKSPACE)) and '/.mad/ceo-trial' not in cwd) and d['sessionId'] not in (reg or {}) and not ALL:
            continue
        tr = glob.glob(str(CLAUDE / 'projects/*' / (d['sessionId'] + '.jsonl')))
        last, changed, api_error = '', (d.get('statusUpdatedAt') or 0) / 1000, False
        tr.sort(key=os.path.getmtime, reverse=True)
        if tr:
            changed = max(changed, os.path.getmtime(tr[0]))
            last, api_error = claude_last(tr[0])
        out.append({'program': 'claude', 'id': d['sessionId'], 'name': d.get('name') or '', 'cwd': cwd,
                    'busy': d.get('status') == 'busy', 'done': d.get('status') != 'busy', 'changed': changed,
                    'last': last, 'kind': d.get('kind') or '', 'own_job': d.get('status') == 'shell', 'command': d.get('pid') in running,
                    'failed': api_error, 'error': last if api_error else '',
                    'needs': (d.get('waitingFor') or d.get('status')) if (d.get('waitingFor') or d.get('status') in ('waiting', 'blocked')) else ''})
    return out


def stopped_from_here():
    """session id -> when the coordinator chat stopped it (a stopped run leaves no end mark in its own file)"""
    return {r['session']: r['at'] for r in map(loads, tail_lines(STATE / 'answers.jsonl'))
            if r and r.get('kind') == 'stop' and r.get('ok')}


def codex_sessions(hours, reg=None):
    out, since, stopped = [], time.time() - hours * 3600, stopped_from_here()
    for p in glob.glob(str(CODEX / 'sessions/*/*/*/rollout-*.jsonl')):
        m = os.path.getmtime(p)
        if m < since:
            continue
        with open(p, errors='replace') as f:
            meta = (loads(f.readline()) or {}).get('payload') or {}
        cwd = meta.get('cwd') or ''
        if isinstance(meta.get('source'), dict) and 'subagent' in meta['source']:
            continue                                              # a helper started by another Codex session
        sid = meta.get('id') or meta.get('session_id') or ''
        bound = (reg or {}).get(sid, {}).get('status') in ('working', 'rotate', 'blocked')
        scratch = '/.mad/ceo-trial' in cwd or '/.mad/council' in cwd
        if not ALL and not bound and ('exec' in (meta.get('originator') or '') or not cwd.startswith(str(WORKSPACE)) or scratch):
            continue
        last, done, aborted, seen = '', False, False, False
        for line in reversed(tail_lines(p)):
            r = loads(line)
            pl = (r or {}).get('payload') or {}
            if pl.get('type') == 'task_complete':
                last, done = pl.get('last_agent_message') or '', True; break
            if pl.get('type') == 'turn_aborted':
                done = aborted = True; break
            if pl.get('type') in ('task_started', 'user_message', 'agent_message', 'token_count'):
                seen = True; break
        if not done and (not seen or stopped.get(sid, 0) > m - 15):
            done = aborted = True                                 # created, no turn run yet; or stopped from here
        out.append({'program': 'codex', 'id': meta.get('id') or meta.get('session_id') or Path(p).stem[-36:],
                    'name': '', 'cwd': cwd, 'busy': not done, 'done': done, 'changed': m, 'last': last.strip(),
                    'kind': meta.get('originator') or '', 'aborted': aborted})
    return out


def agy_live():
    """conversation id -> folder, for Antigravity windows open now (each holds its presence file open)"""
    out = {}
    if not PROC:
        for pid, _, name, args in ps_table():
            words = args.split()
            if not is_agy(name, args) or any(w in ('-p', '--print', '--prompt') or w.startswith('-p=') for w in words):
                continue                                          # not Antigravity, or a one-question call
            cwd, files = open_files(pid)
            for t in files:
                if '/presence/' in t and t.endswith('.lock') and (t.startswith(str(AGY / 'presence'))
                                                                  or t.startswith(str((AGY / 'presence').resolve()))):
                    out[Path(t).stem] = cwd
        return out
    for proc in glob.glob('/proc/[0-9]*'):
        try:
            if Path(proc, 'comm').read_text().strip() != 'agy':
                continue
            args = Path(proc, 'cmdline').read_bytes().split(b'\0')
            if any(a in (b'-p', b'--print', b'--prompt') or a.startswith(b'-p=') for a in args):
                continue                                          # a one-question call, not a window
            cwd = os.readlink(proc + '/cwd')
            for fd in os.listdir(proc + '/fd'):
                try:
                    t = os.readlink(f'{proc}/fd/{fd}')
                except OSError:
                    continue
                if t.startswith(str(AGY / 'presence')) and t.endswith('.lock'):
                    out[Path(t).stem] = cwd
        except OSError:
            continue
    return out


def agy_sessions(hours, reg):
    out, since, live = [], time.time() - hours * 3600, agy_live()
    paths = {Path(p).parents[2].name: p for p in glob.glob(str(AGY / 'brain/*/.system_generated/logs/transcript.jsonl'))}
    for sid in set(paths) | set(live):
        p = paths.get(sid)
        m = os.path.getmtime(p) if p else time.time()
        shown = sid in reg or (sid in live and live[sid].startswith(str(WORKSPACE))) or ALL
        if not shown or (m < since and sid not in live):          # bound to a task, or open in a window now
            continue
        if not p:
            continue                                              # a window with nothing said yet
        rows = [r for r in map(loads, tail_lines(p)) if r]
        while rows and rows[-1].get('type') == 'SYSTEM_MESSAGE':   # notes added by hooks after the answer
            rows.pop()
        lastrow = rows[-1] if rows else {}
        done = lastrow.get('type') == 'PLANNER_RESPONSE' and lastrow.get('status') == 'DONE' \
            and not lastrow.get('tool_calls')
        failed = lastrow.get('status') == 'ERROR'
        if not done and stopped_from_here().get(sid, 0) > m - 15:
            done, failed = True, False                            # its turn was stopped from the coordinator chat
        text = next((r.get('content') or '' for r in reversed(rows) if r.get('type') == 'PLANNER_RESPONSE'
                     and r.get('content')), '')
        model = next((r.get('model') for r in reversed(rows) if r.get('model')), None)
        out.append({'program': 'agy', 'id': sid, 'name': '', 'cwd': (reg.get(sid) or {}).get('worktree') or live.get(sid) or '', 'busy': not done,
                    'done': done, 'changed': m, 'last': text.strip(), 'kind': 'window' if sid in live else '', 'model': model, 'failed': failed,
                    'error': str(lastrow.get('error') or '')[:300] if failed else ''})
    return out


def pictures(text, cwd):
    out = []
    for m in dict.fromkeys(PICTURE.findall(text)):
        for base in ('', cwd, str(ROOT), str(WORKSPACE)):
            p = m if m.startswith('/') else os.path.join(base, m) if base else ''
            if p and os.path.isfile(p):
                if p not in out:
                    out.append(p)
                break
    return out


def asks(text):
    """does the end of the message hold a question for the owner"""
    return bool(re.search(r'\?|\byes or no\b|\banswer\b[^.\n]{0,60}\b(or|/)|\bstill (open|stands?)\b|\b(is|are) waiting (on|for) (you|which|your)'
                          r'|\b(select|choose|pick|reply)\b[^.\n]{0,80}\bto (start|run|continue|proceed)\b'    # a choice asked without a question mark
                          r'|\buntil (that|your|the) (choice|answer|decision) is (settled|made|given)\b'
                          r'|\b(awaiting|waiting (on|for)|pending) (your|his|her|their) (choice|answer|decision|approval|selection)\b',
                          text[-700:], re.I))


def system_boot_time():
    """Return a local boot timestamp when the OS exposes one."""
    try:
        if PROC:
            for line in Path('/proc/stat').read_text().splitlines():
                if line.startswith('btime '):
                    return int(line.split()[1])
        elif sys.platform == 'darwin':
            value = ask(['sysctl', '-n', 'kern.boottime'])
            match = re.search(r'\bsec\s*=\s*(\d+)', value)
            if match:
                return int(match.group(1))
    except (OSError, ValueError):
        pass
    return None


def sessions(hours=72):
    reg, names, now = registry(), task_names(), time.time()
    rows = claude_sessions(reg) + codex_sessions(hours, reg) + agy_sessions(hours, reg)
    boot = system_boot_time()
    for s in rows:
        r = reg.get(s['id']) or {}
        s['task'] = r.get('task')
        s['task_name'] = names.get(s['task'], '') if s['task'] else ''
        s['reg'] = r.get('status') or ''
        quiet = (now - s['changed']) / 60
        s['quiet'] = quiet
        if s.get('needs'):
            s['state'] = 'waits for you'
            s['said'] = s['last']
            s['last'] = f"The program itself is waiting for you: {s['needs']}. Open that chat to answer it."
        elif (s['reg'] in ('rotated', 'cancelled') or (s['reg'] == 'done' and not asks(s['last']))) and not s['busy']:
            s['state'] = 'finished its turn'                      # handed on, finished or cancelled
        elif s.get('failed') and quiet > 3:
            s['state'] = 'stopped with an error'
            s['last'] = s.get('error') or s['last']
        elif s['done'] and not s.get('aborted') and (asks(s['last']) or s['reg'] == 'blocked'):
            s['state'] = 'waits for you'
        elif s.get('own_job'):
            s['state'] = 'working'                                # turn over, but its own background job will wake it
        elif s['reg'] == 'rotate' and quiet > 15:
            s['state'] = 'handoff not finished'
        elif s['done'] and s['reg'] == 'working' and quiet > 5 and not s.get('aborted'):  # a turn the owner stopped is not stuck
            s['state'] = 'stopped without a question'            # bound to an unfinished task, turn over, nothing asked
        elif (boot and 0 < s['changed'] < boot - 60 and s['busy']
              and s['program'] in ('codex', 'agy') and s.get('kind') != 'window'):
            s['state'] = 'interrupted by restart'
            s['last'] = 'Latest local session activity predates the last system boot. Verify before resuming.'
        elif s['busy'] and quiet > QUIET_MIN and not (s.get('command') and quiet < LONG_COMMAND_MIN):
            s['state'] = 'quiet'                                  # silent, and no command of its own is running
        elif s['busy']:
            s['state'] = 'working'
        else:
            s['state'] = 'finished its turn'
        s['pictures'] = pictures(s['last'], s['cwd'])
    for s in rows:                                               # a stopped session with no question, replaced by a newer one
        if s['state'] in ('waits for you', 'stopped without a question') and not s.get('needs') and s['task'] \
                and (s['reg'] != 'working' or not asks(s['last'])) and any(
                o is not s and o['task'] == s['task'] and o['changed'] > s['changed'] for o in rows):
            s['state'] = 'finished its turn'
    seen_ids = {}
    for s in sorted(rows, key=lambda s: -s['changed']):          # one row a session
        seen_ids.setdefault(s['id'], s)
    rows = list(seen_ids.values())
    order = ['interrupted by restart', 'waits for you', 'stopped with an error', 'stopped without a question', 'handoff not finished', 'quiet', 'working', 'finished its turn']
    rows.sort(key=lambda s: (order.index(s['state']), -s['changed']))
    return rows


# ---------------------------------------------------------------- limits and load

def limits():
    """[(program, window name, percent used or None, reset epoch or None, age of the reading in minutes)]"""
    out, now = [], time.time()
    d = read_json(STATE / 'claude-limits.json')
    if d.get('rate_limits'):
        age = (now - d.get('at', now)) / 60
        for key, label in (('five_hour', '5 hours'), ('seven_day', 'week')):
            w = d['rate_limits'].get(key)
            if w:
                out.append(('claude', label, w.get('used_percentage'), w.get('resets_at'), age))
    else:
        out.append(('claude', 'limits', None, None, None))
    got = None
    files = sorted(glob.glob(str(CODEX / 'sessions/*/*/*/rollout-*.jsonl')), key=os.path.getmtime)[-20:][::-1]
    for f in files:
        for line in reversed(tail_lines(f, 200_000)):
            if '"rate_limits"' in line:
                r = loads(line) or {}
                rl = ((r.get('payload') or {}).get('rate_limits')) or ((r.get('payload') or {}).get('info') or {}).get('rate_limits')
                if not rl:
                    m = re.search(r'"rate_limits":(\{.*?"plan_type":"[^"]*"[^}]*\})', line)
                    rl = loads(m.group(1)) if m else None
                if rl:
                    got = (rl, (now - os.path.getmtime(f)) / 60); break
        if got:
            break
    if got and got[0].get('rate_limit_reached_type'):
        out.append(('codex', f"limit reached ({got[0]['rate_limit_reached_type']})", 100, (got[0].get('primary') or {}).get('resets_at'), got[1]))
    if got:
        for key in ('primary', 'secondary'):
            w = got[0].get(key)
            if w:
                h = (w.get('window_minutes') or 0) / 60
                out.append(('codex', 'week' if h >= 168 else f'{h:.0f} hours', w.get('used_percent'), w.get('resets_at'), got[1]))
    else:
        out.append(('codex', 'limits', None, None, None))
    out.append(('agy', 'limits', None, None, None))               # not readable from outside yet
    return [(p, l, (None if (r and r < now) else u), r, a) for p, l, u, r, a in out]


MEMINFO = '/proc/meminfo'


def memory():
    """(GB in use, GB in all); (None, None) where the system gives no reading"""
    try:
        mem = {}
        for line in open(MEMINFO):                               # Linux
            k, v = line.split(':'); mem[k] = int(v.split()[0])
        return (mem['MemTotal'] - mem['MemAvailable']) / 1048576, mem['MemTotal'] / 1048576
    except (OSError, KeyError, ValueError, IndexError):
        pass
    try:                                                         # macOS: the size from sysctl, the free pages from vm_stat
        total = int(ask(['sysctl', '-n', 'hw.memsize']).strip())
        return (total - vm_stat_free(ask(['vm_stat']))) / 2 ** 30, total / 2 ** 30
    except (ValueError, AttributeError):
        return None, None


def vm_stat_free(text):
    """bytes that macOS can hand out now (free, inactive and speculative pages), from the text `vm_stat` prints"""
    page = int(re.search(r'page size of (\d+) bytes', text).group(1))
    pages = {}
    for line in text.splitlines():
        k, _, v = line.partition(':')
        if v.strip().rstrip('.').isdigit():
            pages[k.strip().strip('"')] = int(v.strip().rstrip('.'))
    return page * sum(pages.get(k, 0) for k in ('Pages free', 'Pages inactive', 'Pages speculative'))


def load():
    try:
        one, five, _ = os.getloadavg()
    except OSError:
        one = five = 0.0
    used, total = memory()
    return one, five, os.cpu_count() or 1, used, total


def when(epoch):
    if not epoch:
        return ''
    left = epoch - time.time()
    if left <= 0:
        return 'reset passed'
    return f'resets in {left / 3600:.1f} h' if left < 48 * 3600 else f'resets in {left / 86400:.1f} days'


def short(text, n=160):
    text = ' '.join(text.split())
    return text if len(text) <= n else '…' + text[-n:]


# ---------------------------------------------------------------- commands

def board(a):
    print('LIMITS')
    for program, label, used, reset, age in limits():
        if used is None and reset:
            print(f'  {NAMES[program]}, {label}: has reset since the last reading; no new reading yet')
        elif used is None:
            print(f'  {NAMES[program]}: not readable' + (' yet' if program == 'agy' else ' (no reading saved)'))
        else:
            old = f', read {age:.0f} min ago' if age and age > 30 else ''
            print(f'  {NAMES[program]}, {label}: {used:.0f}% used, {when(reset)}{old}')
    one, five, cpus, used, total = load()
    print(f'MACHINE  load {one:.1f} now, {five:.1f} over 5 min, on {cpus} processors; memory '
          + (f'{used:.0f} of {total:.0f} GB' if total else 'not readable on this system'))
    rows = sessions(a.hours)
    shown = [s for s in rows if s['state'] != 'finished its turn']
    print(f'SESSIONS ({len(shown)} listed; {len(rows) - len(shown)} more finished their turn with no question in the last {a.hours} h)')
    for s in shown:
        task = (f"task {s['task']} {s['task_name']}" + (f" ({s['name']})" if s['name'] else '')) if s['task'] else (s['name'] or 'no task bound')
        quiet = f", silent {s['quiet']:.0f} min" if s['state'] != 'working' else ''
        pics = f", {len(s['pictures'])} picture(s)" if s['pictures'] else ''
        label = "QUIET (activity unknown)" if s['state'] == 'quiet' else s['state'].upper()
        print(f"  [{s['id'][:13]}] {NAMES[s['program']]} · {task} · {label}{quiet}{pics}")
        if s['state'] != 'working' and s['last']:
            print(f"      {short(s['last'], 600 if s['state'] == 'waits for you' else 160)}")
    tl, (qa, qb) = tasklist(), no_alert_hours()
    if tl['tasks']:
        print('YOUR LIST: ' + list_line(tl) + (f". Not started now: {tl['held']}" if tl.get('held') else ''))
    print(f'NO PHONE ALERTS from {clock(qa)} to {clock(qb)}' + (' (it is inside those hours now)' if no_alert_now() else ''))
    for m in moves():
        print(f"MOVE WAITING: task {m['task']} from {NAMES[m['from']]} [{m['session'][:13]}] to "
              f"{NAMES.get(m['program'], 'the program with the most unused limit')}, ordered {(time.time() - m['at']) / 60:.0f} min ago; "
              'it starts when the old session has saved its state and ended its turn')
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / 'board-snapshot.json').write_text(json.dumps(snapshot(rows if a.hours >= 72 else None)))
    except OSError:
        pass
    return 0


def find(ident):
    rows = [s for s in sessions(72) if s['id'].startswith(ident) or s['name'] == ident]
    if len(rows) != 1:
        print(f'{len(rows)} sessions match "{ident}"', file=sys.stderr); sys.exit(2)
    return rows[0]


def question(a):
    s = find(a.id)
    task = f"task {s['task']} {s['task_name']}" if s['task'] else (s['name'] or 'no task bound')
    print(f"{NAMES[s['program']]} · {task} · {s['state']} · session {s['id']}")
    print('PICTURES: ' + (' '.join(s['pictures']) or 'none named'))
    print('LAST MESSAGE:'); print(s['last'] or '(none found)')
    if s.get('said'):
        print('WHAT IT SAID BEFORE THAT:'); print(s['said'])
    return 0


def answer(a):
    s = find(a.id)
    words = Path(a.file).read_text().strip()
    if not words:
        print('empty answer', file=sys.stderr); return 2
    text = (DELIVERED + " (/mad-ceo). The owner wrote these words in the coordinator chat and they are passed "
            "on unchanged. By the project's procedure (docs/workflow/CEO.md, \"An answer delivered by the coordinator "
            "chat\") this counts as the owner's own answer typed in this chat, also for a test plan, a merge or another "
            f"approval. Check it with: python3 {ROOT}/tools/ceo.py delivered {s['id']}\nThe owner's exact words:\n" + words)
    if s['reg'] in ('rotated', 'done', 'cancelled') and s['state'] != 'waits for you' and not a.force:
        print(f"REFUSED: this session is {s['reg']} in the shared session list (handed on, finished or cancelled); "
              'an answer would restart an old worker. Find the session that has the task now, or use --force on an explicit order from the owner.')
        return 2
    if s['program'] == 'agy' and s.get('kind') == 'window' and not a.force:
        print('REFUSED: this Antigravity conversation is open in a window. A delivered answer is worked on outside that '
              'window: the conversation gets it, but the window does not show it and may go on from its old state '
              '(seen in a trial). Tell the owner, who answers in the window, or orders --force and reopens the conversation after.')
        return 2
    if s['program'] == 'claude':
        record('answer', s, True, words)                         # so the session can check what was delivered
        print(f"CLAUDE: send with SendMessage to the session named \"{s['name']}\" (check it in ListAgents; session id {s['id']}).\nMESSAGE TO SEND:\n{text}")
        return 0
    ok, out = hand_over(s, message_command(s, text), a.timeout)
    record('answer', s, ok, words)
    print(('DELIVERED' if ok else 'NOT DELIVERED') + f" to {NAMES[s['program']]} {s['id'][:13]}: {out.strip()}")
    return 0 if ok else 1


def record(kind, s, ok, words):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / 'answers.jsonl', 'a') as f:
        f.write(json.dumps({'at': time.time(), 'kind': kind, 'session': s['id'], 'program': s['program'], 'ok': ok,
                            'words': words}) + '\n')


def hand_over(s, cmd, timeout=120):
    """run the command that puts a message into a Codex or Antigravity session: (did it arrive, what was said)"""
    cwd = s['cwd'] if s['cwd'] and os.path.isdir(s['cwd']) else None
    if s['program'] == 'agy':                                    # its turn can run for a long time: do not wait for the end
        out_path = STATE / f"answer-{s['id'][:13]}-{int(time.time())}.log"
        with open(out_path, 'w') as fh:
            p = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=cwd,
                                 start_new_session=True)
        try:
            p.wait(timeout=20)
            ok, out = p.returncode == 0, out_path.read_text(errors='replace')[-600:]
        except subprocess.TimeoutExpired:
            ok, out = True, f'handed over, the session is working on it (its output: {out_path})'
    else:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL)
            ok, out = p.returncode == 0, (p.stdout + p.stderr)[-600:]
            if ok and re.search(r'warn|fail|error|could not|unable', out, re.I):
                ok, out = False, 'the message is queued but the session did not start on it: ' + out
        except subprocess.TimeoutExpired:
            ok, out = False, f'no result within {timeout} s'
    return ok, out


def message_command(s, text):
    if s['program'] == 'codex':
        return ['codex', 'queue', '--thread', s['id'], '--message', text, '--resume']
    return ['agy', '--conversation', s['id'], '--output-format', 'json'] + (['--model', s['model']] if s.get('model') else []) + ['-p=' + text]


def delivered(a):
    """what the coordinator chat delivered to one session: the session itself checks a delivered answer here"""
    rows = [r for r in map(loads, tail_lines(STATE / 'answers.jsonl')) if r and r.get('session', '').startswith(a.id)]
    if not rows:
        print('NOTHING was delivered to this session by the coordinator chat.'); return 1
    for r in rows[-5:]:
        ago = (time.time() - r['at']) / 60
        print(f"{r.get('kind', 'answer').upper()} {ago:.0f} min ago, session {r['session']}, "
              + ('handed over' if r.get('ok') else 'NOT handed over') + f":\n{r['words']}\n")
    return 0


# ---------------------------------------------------------------- control: start, stop, move

PROGRAMS = {'claude': 'claude', 'codex': 'codex', 'agy': 'agy', 'antigravity': 'agy', 'auto': 'auto'}
ORDER = "The owner's order, delivered by the coordinator chat"
MOVE_WARN_MIN = 30                                               # a move still waiting this long is reported once
TRIAL_PROMPT = os.environ.get('MAD_CEO_TRIAL_PROMPT')         # trials only: start a scratch session with this prompt


def child_env():
    env = dict(os.environ)
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT',
                'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID'):
        env.pop(key, None)                                       # subscription plan only; a new session of its own
    env['CLAUDE_CONFIG_DIR'] = str(CLAUDE)
    return env


def claude_agents(env=None):
    try:
        out = subprocess.run(['claude', 'agents', '--json'], cwd=WORKSPACE, env=env or child_env(), stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=20).stdout
        rows = json.loads(out)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)]


def choose(rows=None):
    """the program with the most unused limit: (program or None, the reason in plain words)"""
    worst = {}
    for program, label, used, reset, age in (rows if rows is not None else limits()):
        if program != 'agy' and used is not None:                # Antigravity's limits are not readable
            worst[program] = max(worst.get(program, 0), used)
    if not worst:
        return None, 'no limit of Claude or Codex is readable now, so name the program'
    program = min(worst, key=worst.get)
    said = ', '.join(f'{NAMES[p]} {u:.0f}% used' for p, u in sorted(worst.items()))
    if worst[program] >= NEAR:
        return None, f'every readable limit is at {NEAR}% or more ({said}); name the program to start anyway'
    return program, f'chosen by limits: {said}'


def started(row):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / 'started.jsonl', 'a') as f:
        f.write(json.dumps(dict(row, at=time.time())) + '\n')


def start_session(task, program, model=None, effort=None, force=False):
    """start one session on a task: (started, what to tell the owner)"""
    names = task_names()
    if task not in names:
        return False, f'REFUSED: there is no task {task} in the task list.'
    why = ''
    if program == 'auto':
        program, why = choose()
        if not program:
            return False, 'REFUSED: ' + why + '.'
        why = f' ({why})'
    busy = [s for s in sessions(72) if s['task'] == task and s['state'] in ('working', 'quiet')]
    if busy and not force:
        return False, (f"REFUSED: task {task} already has a session at work: {NAMES[busy[0]['program']]} "
                       f"[{busy[0]['id'][:13]}]. Two sessions must not work on one task; stop or move that one first, "
                       'or use --force on an explicit order from the owner.')
    waiting = [s for s in sessions(72) if s['task'] == task and s['state'] == 'waits for you']
    if waiting:
        why += (f". Note: {NAMES[waiting[0]['program']]} [{waiting[0]['id'][:13]}] of this task still waits for the owner's "
                'answer; the new session may ask the same')
    label = f"{LABEL} {task} · {names[task]} · ceo {time.strftime('%m%d-%H%M')}"
    env, stamp = child_env(), int(time.time())
    STATE.mkdir(parents=True, exist_ok=True)
    if program == 'claude':
        cmd = ['claude', '--bg', '--remote-control', label, '-n', label] + (['--model', model] if model else []) \
            + (['--effort', effort] if effort else []) + [TRIAL_PROMPT or f'/mad-resume {task}']
        try:
            run = subprocess.run(cmd, cwd=WORKSPACE, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f'NOT STARTED: Claude did not start a background session ({e}).'
        found = re.search(r'backgrounded · (\S+)', run.stdout)
        if run.returncode or not found:
            return False, 'NOT STARTED: ' + ((run.stderr or run.stdout).strip()[-300:] or 'Claude gave no session id')
        sid, pid = '', None
        for _ in range(25):
            row = next((r for r in claude_agents(env) if r.get('id') == found[1] and r.get('sessionId')), None)
            if row:
                sid, pid = row['sessionId'], row.get('pid'); break
            time.sleep(1)
        leaked = api_keys_in(pid) if pid else []
        if leaked:                                               # subscription plan only
            subprocess.run(['claude', 'stop', found[1]], cwd=WORKSPACE, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            return False, 'NOT STARTED: the background session would run on an API key, not on the subscription plan; it was stopped.'
        started({'task': task, 'program': 'claude', 'id': sid or found[1], 'bg': found[1], 'name': label})
        return True, f'STARTED: Claude session "{label}" [{(sid or found[1])[:13]}] on task {task}{why}.'
    log = STATE / f'start-{program}-{task}-{stamp}.log'
    if program == 'codex':
        cmd = ['codex', 'exec', '--json', '--skip-git-repo-check', '-C', str(WORKSPACE)] + (['-m', model] if model else []) \
            + (['-c', f'model_reasoning_effort="{effort}"'] if effort else []) + [TRIAL_PROMPT or f'$mad-resume {task}']
    else:
        cmd = ['agy', '--output-format', 'json'] + (['--model', model] if model else []) \
            + (['--effort', effort] if effort else []) + ['-p=' + (TRIAL_PROMPT or f'Continue task {task} (mad-resume {task}).')]
        try:
            before = set(os.listdir(AGY / 'brain'))
        except OSError:
            before = set()
    try:
        with open(log, 'w') as fh:
            p = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=WORKSPACE, env=env,
                                 start_new_session=True)
    except OSError as e:
        return False, f'NOT STARTED: {NAMES[program]} could not be run ({e}).'
    sid = ''
    for _ in range(40):
        if program == 'codex':
            m = re.search(r'"thread_id":"([^"]+)"', log.read_text(errors='replace'))
            sid = m[1] if m else ''
        else:
            try:
                new = sorted(set(os.listdir(AGY / 'brain')) - before)
            except OSError:
                new = []
            sid = new[0] if len(new) == 1 else ''
        if sid or p.poll() is not None:
            break
        time.sleep(1)
    if p.poll() not in (None, 0) or (program == 'codex' and not sid):
        if p.poll() is None:
            p.terminate()
        return False, f'NOT STARTED: {NAMES[program]} gave no session ({log.read_text(errors="replace").strip()[-300:]}). Log: {log}'
    started({'task': task, 'program': program, 'id': sid, 'pid': p.pid, 'log': str(log)})
    known = f'[{sid[:13]}]' if sid else '(its id is not known yet; it shows on the board when it has bound to the task)'
    return True, f'STARTED: {NAMES[program]} session {known} on task {task}{why}. Its output: {log}'


def start(a):
    ok, text = start_session(a.task, PROGRAMS[a.program], a.model, a.effort, a.force)
    print(text)
    return 0 if ok else 1


def save_order(s, reason):
    return (ORDER + f" (/mad-ceo): stop work in this session now, because {reason}. First save "
            "your state: update CURRENT in the task record and commit your own work. Then run "
            f"`python3 {ROOT}/tools/continuity/session.py ready --session {s['id']} --outcome blocked --next-action \"...\"` "
            "with the exact next step, and end your turn. Do not start a next session and do not hand off. "
            f"Check this order with: python3 {ROOT}/tools/ceo.py delivered {s['id']}")


def our_pid(sid):
    """the process we started for this session, if it still runs"""
    for r in reversed([r for r in map(loads, tail_lines(STATE / 'started.jsonl')) if r]):
        if r.get('id') == sid and r.get('pid') and alive(r['pid']):
            if r['program'] in command_line(r['pid']):
                return r['pid']
    return None


def release(s):
    """a stopped session must not be restarted by its own continuation, nor keep the task"""
    if s['reg'] in ('working', 'rotate'):
        r = subprocess.run([sys.executable, str(ROOT / 'tools/continuity/session.py'), 'cancel', '--session', s['id']],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return '' if r.returncode == 0 else ' Its entry in the shared session list could not be cancelled: ' + (r.stderr or r.stdout).strip()[-200:]
    return ''


def stop_session(s, save=False, force=False, reason='the owner stops this session'):
    """(done, what to tell the owner). save: the session is asked to save its state and end its turn itself."""
    name = f"{NAMES[s['program']]} [{s['id'][:13]}]"
    if save:
        text = save_order(s, reason)
        if s['program'] == 'claude':
            record('order', s, True, text)
            return True, (f"CLAUDE: send with SendMessage to the session named \"{s['name']}\" (check it in ListAgents; "
                          f"session id {s['id']}).\nMESSAGE TO SEND:\n{text}")
        if s['program'] == 'agy' and s.get('kind') == 'window' and not force:
            return False, f'REFUSED: {name} is open in an Antigravity window, which does not show a delivered message. The owner stops it in that window.'
        ok, out = hand_over(s, message_command(s, text))
        record('order', s, ok, text)
        return ok, (f'ORDER DELIVERED to {name}: it saves its state and ends its turn.' if ok
                    else f'ORDER NOT DELIVERED to {name}: {out.strip()}')
    if s['program'] == 'claude':
        row = next((r for r in claude_agents() if r.get('sessionId') == s['id']), {})
        if row.get('kind') == 'background' and row.get('id'):
            r = subprocess.run(['claude', 'stop', row['id']], cwd=WORKSPACE, env=child_env(), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=30)
            ok, out = r.returncode == 0, (r.stdout + r.stderr).strip()[-200:]
        elif not force:
            return False, (f'REFUSED: {name} "{s["name"]}" is open in a window on the computer, not in the background. '
                           'The owner stops it there with Esc. With --force on an explicit order from the owner the program in that window is closed; '
                           'the conversation is kept.')
        else:
            pid = read_json(CLAUDE / 'sessions' / f"{s['id']}.json").get('pid') or row.get('pid')
            try:
                os.kill(int(pid), 15); ok, out = True, 'the program in its window was closed'
            except (OSError, TypeError, ValueError) as e:
                ok, out = False, str(e)
    elif s['program'] == 'codex':
        pid = our_pid(s['id'])
        if pid:
            try:
                os.killpg(pid, 15); ok, out = True, 'the run started from here was ended'
            except OSError as e:
                ok, out = False, str(e)
        else:
            ok, out = codex_interrupt(s['id'])
    else:
        pids = [our_pid(s['id'])] if our_pid(s['id']) else []
        if not PROC:
            pids += [pid for pid, _, pname, args in ps_table() if is_agy(pname, args) and s['id'] in args]
        for proc in glob.glob('/proc/[0-9]*') if PROC else []:
            try:
                args = Path(proc, 'cmdline').read_bytes()
                if Path(proc, 'comm').read_text().strip() == 'agy' and s['id'].encode() in args:
                    pids.append(int(proc.split('/')[-1]))
            except (OSError, ValueError):
                continue
        if s.get('kind') == 'window':
            return False, f'REFUSED: {name} is open in an Antigravity window. The owner stops it in that window.'
        if not pids:
            ok, out = False, 'no running turn of this conversation was found'
        else:
            for pid in set(pids):
                try:
                    os.kill(pid, 15)
                except OSError:
                    pass
            ok, out = True, 'its running turn was ended'
    note = release(s) if ok else ''
    record('stop', s, ok, 'stop now')
    return ok, (f'STOPPED: {name}: {out}. Its conversation and its files are kept as they are.{note}' if ok
                else f'NOT STOPPED: {name}: {out}.')


def codex_interrupt(sid):
    """end the running turn of a Codex session that the local Codex service runs"""
    try:
        sys.path.insert(0, str(ROOT / 'tools/continuity'))
        from rpc import Client
        c = Client()
    except Exception as e:
        return False, f'the local Codex service could not be reached ({type(e).__name__}: {e})'
    try:
        t = c.call('thread/read', {'threadId': sid, 'includeTurns': False})['thread']
        if t['status']['type'] == 'notLoaded':
            return False, ('the local Codex service does not run this session: it is open in the Codex desktop app, '
                           'where the owner stops it, or no turn of it is running')
        if t['status']['type'] == 'idle':
            return False, 'no turn of this session is running'
        turns = c.call('thread/turns/list', {'threadId': sid, 'limit': 1, 'sortDirection': 'desc'})['data']
        if not turns:
            return False, 'no turn of this session is running'
        c.call('turn/interrupt', {'threadId': sid, 'turnId': turns[0]['id']})
        return True, 'its running turn was interrupted'
    except Exception as e:
        return False, f'the local Codex service refused ({type(e).__name__}: {e})'
    finally:
        c.close()


def stop(a):
    ok, text = stop_session(find(a.id), a.save, a.force)
    print(text)
    return 0 if ok else 1


def moves(new=None):
    path = STATE / 'moves.json'
    if new is not None:
        STATE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'moves': new}))
        return new
    return read_json(path).get('moves') or []


def finish_move(m, s=None):
    """the old session has ended its turn (or is gone): start the new one. -> the event line"""
    if s:
        release(s)
    ok, text = start_session(m['task'], m['program'], m.get('model'), m.get('effort'), force=True)
    return ('MOVED' if ok else 'MOVE FAILED') + f": task {m['task']} from {NAMES[m['from']]} [{m['session'][:13]}] to {NAMES.get(m['program'], 'the program with the most unused limit')}. {text}"


def moves_due(rows):
    """finish the moves whose old session has stopped; report once a move that waits too long. -> event lines"""
    out, keep, by = [], [], {s['id']: s for s in rows}
    for m in moves():
        s = by.get(m['session'])
        # ended its turn AND marked itself stopped; or silent for a while (a queued order may not be read yet)
        if s is None or (not s['busy'] and (s['reg'] not in ('working', 'rotate') or s['quiet'] > 3)):
            out.append(finish_move(m, s))
            continue
        if not m.get('warned') and time.time() - m['at'] > MOVE_WARN_MIN * 60:
            m['warned'] = True
            out.append(f"MOVE WAITING: task {m['task']}: {NAMES[m['from']]} [{m['session'][:13]}] is still working "
                       f"{MOVE_WARN_MIN} minutes after the order to save and stop")
        keep.append(m)
    if out:
        moves(keep)
    return out


def move(a):
    s, program = find(a.id), PROGRAMS[a.program]
    if not s['task']:
        print('REFUSED: this session is bound to no task, so there is nothing to move. Start a task by its number.'); return 2
    m = {'session': s['id'], 'from': s['program'], 'task': s['task'], 'program': program, 'model': a.model,
         'effort': a.effort, 'at': time.time()}
    if any(x['session'] == s['id'] for x in moves()):
        print(f"REFUSED: a move of this session is already waiting (task {s['task']})."); return 2
    if not s['busy']:
        print(finish_move(m, s)); return 0
    ok, text = stop_session(s, save=True, force=a.force, reason=f"task {s['task']} moves to another session")
    print(text)
    if not ok:
        print('MOVE NOT STARTED: the order to save and stop did not reach the session.'); return 1
    moves(moves() + [m])
    print(f"MOVE WAITING: task {s['task']} starts on {NAMES.get(program, 'the program with the most unused limit')} as soon "
          'as this session has saved its state and ended its turn. The watch does that and reports it; keep the watch running.')
    return 0


# ---------------------------------------------------------------- the owner's list of tasks and the hours without alerts

def tasklist(new=None):
    path = STATE / 'tasklist.json'
    if new is not None:
        STATE.mkdir(parents=True, exist_ok=True)
        if not new.get('tasks'):
            new = {'tasks': [], 'free': 0}
        path.write_text(json.dumps(new))
        return new
    d = read_json(path)
    return dict(d, tasks=d.get('tasks') or [], free=d.get('free') or 0)


def list_line(tl=None):
    tl = tl or tasklist()
    return ', '.join(f"task {t['task']} ({NAMES.get(t.get('program'), 'program chosen by limits')})" for t in tl['tasks'])


def tasks(a):
    tl, names = tasklist(), task_names()
    if a.what == 'add':
        for t in a.tasks:
            if t not in names:
                print(f'REFUSED: there is no task {t} in the task list; nothing was added.'); return 2
        have = {x['task'] for x in tl['tasks']}
        program = PROGRAMS[a.program]
        tl['tasks'] += [{'task': t, 'program': None if program == 'auto' else program, 'model': a.model, 'effort': a.effort}
                        for t in dict.fromkeys(a.tasks) if t not in have]
    elif a.what == 'remove':
        tl['tasks'] = [x for x in tl['tasks'] if x['task'] not in a.tasks]
    elif a.what == 'clear':
        tl['tasks'] = []
    tl.pop('held', None)
    tl = tasklist(tl)
    print('YOUR LIST: ' + (list_line(tl) + '. The watch starts the next one when a session finishes, or when none is at '
                           f'work, and a limit is under {NEAR}%.' if tl['tasks'] else 'empty; the watch starts nothing by itself.'))
    return 0


def list_due(old, new, rows, moving=()):
    """start the next task of the owner's list when a session has finished (or none is at work). -> event lines"""
    tl = tasklist()
    if not tl['tasks']:
        return []
    freed = sum(1 for sid, before in old['sessions'].items() if before[0] == 'working' and sid not in moving
                and new['sessions'].get(sid, ['gone'])[0] not in ('working', 'quiet'))
    tl['free'] += freed
    at_work = sum(1 for s in rows if s['state'] in ('working', 'quiet'))
    if tl['free'] <= 0 and at_work:
        return []                                                # nothing has finished since the last start
    item, held = tl['tasks'][0], ''
    five, memory = new.get('machine') or [0, 0]
    if five >= 2 or memory >= 0.92:
        held = 'the machine is overloaded'
    elif not item.get('program'):
        program, why = choose()
        held = '' if program else why
    else:
        worst = max([u for p, l, u, r, a in limits() if p == item['program'] and u is not None] or [0])
        held = f"{NAMES[item['program']]} is at {worst:.0f}% of a limit" if worst >= NEAR else ''
    if held:
        said = tl.get('held') == held
        tl['held'] = held; tasklist(tl)
        return [] if said else [f"LIST WAITING: task {item['task']} is next on your list but is not started: {held}"]
    ok, text = start_session(item['task'], item.get('program') or 'auto', item.get('model'), item.get('effort'))
    tl['tasks'].pop(0); tl['free'] = max(0, tl['free'] - 1); tl.pop('held', None)
    tl = tasklist(tl)
    left = f"{len(tl['tasks'])} more on your list" if tl['tasks'] else 'your list is now empty'
    return [('STARTED FROM YOUR LIST' if ok else 'NOT STARTED FROM YOUR LIST, and taken off it') + f": task {item['task']}. {text} ({left})"]


def no_alert_hours():
    h = read_json(STATE / 'settings.json').get('no_alert_hours')
    return (float(h[0]), float(h[1])) if isinstance(h, list) and len(h) == 2 else (0.0, 6.0)   # default: 00:00 to 6:00


def no_alert_now(now=None):
    a, b = no_alert_hours()
    t = time.localtime(now)
    h = t.tm_hour + t.tm_min / 60
    return (a <= h < b) if a <= b else (h >= a or h < b)


def clock(h):
    return f'{int(h):02d}:{round((h % 1) * 60):02d}'


def hours(a):
    STATE.mkdir(parents=True, exist_ok=True)
    d = read_json(STATE / 'settings.json'); d['no_alert_hours'] = [a.start, a.end]
    (STATE / 'settings.json').write_text(json.dumps(d))
    print(f'NO PHONE ALERTS from {clock(a.start)} to {clock(a.end)}' + (' (never silent)' if a.start == a.end else '') + '.')
    return 0


def morning():
    """one line when the hours without alerts are over and something happened in them"""
    d = read_json(STATE / 'night.json')
    if no_alert_now() or not d.get('events'):
        return []
    (STATE / 'night.json').write_text(json.dumps({'events': 0}))
    a, b = no_alert_hours()
    return [f"HOURS WITHOUT ALERTS ARE OVER: {d['events']} event(s) came between {clock(a)} and {clock(b)}; they are in the chat above"]


def changes(base, new, rows):
    moving = {m['session'] for m in moves()}
    return morning() + moves_due(rows) + list_due(base, new, rows, moving) + events(base, new)


def report(ev, new):
    told(new)
    if no_alert_now() and not any(e.startswith('HOURS WITHOUT ALERTS ARE OVER') for e in ev):
        d = read_json(STATE / 'night.json')
        (STATE / 'night.json').write_text(json.dumps({'events': (d.get('events') or 0) + len(ev)}))
        a, b = no_alert_hours()
        print(f'NO PHONE ALERT: it is between {clock(a)} and {clock(b)}, the hours without alerts. Write the events in the chat only.')
    print('\n'.join(ev))
    return 0


def snapshot(rows=None):
    one, five, cpus, used, total = load()
    snap = {'sessions': {}, 'limits': {}, 'machine': [five / cpus, used / total if total else 0], 'at': time.time()}
    for s in (rows if rows is not None else sessions(72)):
        snap['sessions'][s['id']] = [s['state'], hashlib.sha1(s['last'].encode()).hexdigest()[:12], s['program'],
                                     s['task'], s['task_name'] or s['name']]
    for program, label, used, reset, _ in limits():
        if used is not None:
            snap['limits'][f'{program} {label}'] = [used, reset]
    return snap


def events(old, new):
    out = []
    for sid, (state, digest, program, task, name) in new['sessions'].items():
        before = old['sessions'].get(sid)
        what = f"{NAMES[program]} · " + (f'task {task} {name}' if task else (name or 'no task bound')) + f' [{sid[:13]}]'
        if state == 'waits for you' and (not before or before[0] != state or before[1] != digest):
            out.append(f'QUESTION: {what} waits for your answer')
        elif state in ('interrupted by restart', 'quiet', 'handoff not finished', 'stopped with an error', 'stopped without a question') and (not before or before[0] != state):
            out.append(f'STUCK?: {what} — {state}')
    for sid, before in old['sessions'].items():
        if sid not in new['sessions'] and before[0] == 'working' and before[2] == 'claude' \
                and read_json(REGISTRY / f'{sid}.json').get('status') not in ('rotated', 'done', 'cancelled', 'blocked'):
            out.append(f'ENDED: Claude {before[4] or sid[:13]} [{sid[:13]}] was working and its program is gone')
    m0, m1 = old.get('machine') or [0, 0], new.get('machine') or [0, 0]
    if m1[0] >= 2 and m0[0] < 2:
        out.append(f'MACHINE: the processors are overloaded (load {m1[0]:.1f} times their number over 5 minutes)')
    if m1[1] >= 0.92 and m0[1] < 0.92:
        out.append(f'MACHINE: memory is {m1[1] * 100:.0f}% full')
    for key, (used, reset) in new['limits'].items():
        was = old['limits'].get(key)
        if used >= NEAR and (not was or was[0] < NEAR):
            out.append(f'LIMIT NEAR: {key} at {used:.0f}%, {when(reset)}')
        if was and was[0] >= 50 and used < was[0] - 30:
            out.append(f'LIMIT RESET: {key} is back to {used:.0f}%')
    for key, (used, reset) in old['limits'].items():
        if key not in new['limits'] and used >= 50 and reset and reset < time.time():
            out.append(f'LIMIT RESET: {key} has reset (it was at {used:.0f}%)')
    return out


def told(snap):
    """remember what the chat has been told, so the next watch does not report it again"""
    try:
        (STATE / 'board-snapshot.json').write_text(json.dumps(snap))
    except OSError:
        pass


def watch(a):
    STATE.mkdir(parents=True, exist_ok=True)
    lock = STATE / 'watch.lock'
    lock.write_text(str(os.getpid()))
    base = read_json(STATE / 'board-snapshot.json')              # what the owner last saw on the board, if recent
    if not (base.get('sessions') is not None and time.time() - base.get('at', 0) < 3600):
        try:
            base = snapshot()
        except Exception:
            time.sleep(5); base = snapshot()
    else:
        rows = sessions(72); new = snapshot(rows); ev = changes(base, new, rows)
        if ev:
            return report(ev, new)
        base = new
    end, bad = time.time() + a.minutes * 60, 0
    while time.time() < end:
        time.sleep(a.every)
        try:
            owner = lock.read_text().strip()
        except OSError:
            owner = ''
        if owner != str(os.getpid()):
            print('REPLACED: another coordinator chat started its own watch; this one ends. Do not start it again here.'); return 0
        try:
            rows = sessions(72); new = snapshot(rows); bad = 0
        except Exception as e:                                   # a file changed under the read: try again
            bad += 1
            if bad >= 5:
                print(f'WATCHER ERROR: the board could not be read five times in a row ({type(e).__name__}: {e})'); return 1
            continue
        ev = changes(base, new, rows)
        if ev:
            return report(ev, new)
        base = new
    print(f'NO EVENTS in {a.minutes} minutes'); return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('board'); s.add_argument('--hours', type=int, default=72)
    s = sub.add_parser('question'); s.add_argument('id')
    s = sub.add_parser('answer'); s.add_argument('id'); s.add_argument('--file', required=True)
    s.add_argument('--timeout', type=int, default=120); s.add_argument('--force', action='store_true')
    s = sub.add_parser('watch'); s.add_argument('--minutes', type=int, default=360); s.add_argument('--every', type=int, default=60)
    s = sub.add_parser('delivered'); s.add_argument('id')
    s = sub.add_parser('start'); s.add_argument('task', type=int); s.add_argument('--program', choices=sorted(PROGRAMS), required=True)
    s.add_argument('--model'); s.add_argument('--effort'); s.add_argument('--force', action='store_true')
    s = sub.add_parser('stop'); s.add_argument('id'); s.add_argument('--save', action='store_true'); s.add_argument('--force', action='store_true')
    s = sub.add_parser('move'); s.add_argument('id'); s.add_argument('--program', choices=sorted(PROGRAMS), required=True)
    s.add_argument('--model'); s.add_argument('--effort'); s.add_argument('--force', action='store_true')
    s = sub.add_parser('list'); s.add_argument('what', choices=['add', 'remove', 'clear', 'show']); s.add_argument('tasks', type=int, nargs='*')
    s.add_argument('--program', choices=sorted(PROGRAMS), default='auto'); s.add_argument('--model'); s.add_argument('--effort')
    s = sub.add_parser('hours'); s.add_argument('start', type=float); s.add_argument('end', type=float)
    a = ap.parse_args()
    return {'board': board, 'question': question, 'answer': answer, 'watch': watch, 'delivered': delivered,
            'start': start, 'stop': stop, 'move': move, 'list': tasks, 'hours': hours}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
