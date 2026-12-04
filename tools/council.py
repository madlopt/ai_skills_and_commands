#!/usr/bin/env python3
"""council.py — Claude, Codex and Gemini (Antigravity, `agy`) discuss one question in bounded rounds.

The procedure, the owner's approval rule and the report format are in
docs/workflow/COUNCIL.md; this script only runs the calls. The session that starts the council (the HOST) is
one of the voices: it writes its own answer into a file and hands it in; the script calls the other programs
in the background on the owner's subscription plans (no API key), read-only, and saves every answer.
"The owner" is the person the sessions work for.

  council.py status --host claude|codex          which models answer now, Codex's plan use, setups to offer the owner
  council.py start  --host H --question FILE --setup "claude=fable,codex=gpt-6.2-astra,agy=gemini-4-neon"
                    --effort low|medium|high --owner-approval "their words"      -> prints the run folder
  council.py round  --run DIR --answer FILE      hand in the host's answer for the next round, call the others
  council.py wait   --run DIR                    keep waiting for a round that is still running, or print its result
  council.py show   --run DIR                    state, answers so far, tokens used

Exit codes: 0 round complete (a program that gave no answer is LEFT OUT and named, the council continues);
2 refused or wrong use. There is no pause: every call has a time limit (tools/council.json) and one second try.
The calls of a round run in a detached worker process: `round` and `wait` wait for it up to --wait seconds (default
100, under the two minutes a session's own command gets by default) and then print "STILL RUNNING" — nothing is lost,
call `wait` again. If the session's command is cut off anyway, the round still runs: call `wait`.
Rounds: 1 separate answers; 2 cross-check, ends with "VERDICT: AGREE" or "VERDICT: DISAGREE"; 3 (only after a
disagreement, and only at medium/high effort) the host's joint draft, signed or disputed by the others.
"""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import argparse, concurrent.futures, datetime, fcntl, glob, json, os, re, shutil, signal, subprocess, sys, threading, time
from pathlib import Path

# The project is the folder above tools/ unless MAD_PROJECT names another. Runtime files go to <project>/.mad/
# (MAD_STATE), which belongs in .gitignore.
ROOT = Path(os.environ.get('MAD_PROJECT') or Path(__file__).resolve().parents[1])
STATE = Path(os.environ.get('MAD_STATE') or ROOT / '.mad')
RUNS = Path(os.environ.get('MAD_COUNCIL_RUNS') or STATE / 'council')
CONFIG = json.loads(Path(os.environ.get('MAD_COUNCIL_CONFIG') or Path(__file__).with_name('council.json')).read_text())
PROGRAMS = ('claude', 'codex', 'agy')
NAMES = {'claude': 'Claude', 'codex': 'Codex', 'agy': 'Gemini (Antigravity)'}
AGY_HOME = Path.home() / '.cache/mad-council'
# What a called Gemini may read. Default: the project. Name a wider folder when the question's sources live beside it.
_READ = os.environ.get('MAD_COUNCIL_READ_ROOT') or str(ROOT)
# In print mode Antigravity cancels the WHOLE turn, with no answer, when the model asks for a shell command that is not
# allowed (seen live: "soft-denying tool confirmation Bash"). Only read_file(...) and
# command(...) are valid permission names; the model is told the list in its prompt.
# Only commands that cannot change a file: no sed (-i), awk, find (-delete, -exec), sort (-o), tree (-o), xxd (-r),
# echo, git branch. The model reads line ranges with its own file-reading tool.
AGY_COMMANDS = ('cat', 'ls', 'grep', 'rg', 'wc', 'head', 'tail', 'nl', 'cut', 'stat', 'file', 'od', 'hexdump', 'du', 'pwd',
                'basename', 'dirname', 'realpath', 'git log', 'git show', 'git diff', 'git status', 'git blame', 'git grep',
                'git ls-files', 'git rev-parse')
# Gemini's working folder is outside the repository (see command()), so its git commands need -C; seen live: a bare
# "git -C <project> status" was refused and cancelled the turn.
AGY_GIT = tuple(f'git -C {ROOT} {c[4:]}' for c in AGY_COMMANDS if c.startswith('git '))
AGY_READ_ONLY = json.dumps({'permissions': {'allow': [f'read_file({_READ})'] + [f'command({c})' for c in AGY_COMMANDS + AGY_GIT]}})
RETRY_NOTE = ('Your previous turn in this council was cancelled and gave NO answer: its last step was refused (a shell '
              'command outside the allowed list), or it failed or came back empty. Run NO shell command in this turn. '
              'Give your answer now from what you have already read, using only your file-reading tool if you must '
              'read more, and say what you could not check. The task again:\n\n')
STEPS_NOTE = ('Your previous turn in this council used all its steps on reading and gave NO answer. Stop reading. Give '
              'your answer now from what you have already read, in a few steps at most, and say what you could not '
              'check. The task again:\n\n')
LIMIT = re.compile(r'rate.?limit|usage.?limit|limit (was |has been )?reached|quota|\b429\b|overloaded|exhausted|'
                   r'out of credits|capacity|too many requests|resource_exhausted', re.I)
AUTH = re.compile(r'not logged in|please (run )?.{0,12}log ?in|unauthori[sz]ed|\b401\b|authentication (failed|required|error)|'
                  r'invalid (api key|credentials)|login required', re.I)
END_MARK = '-- end of round {} --'                         # the last line a finished round prints
WAIT = 100                                                 # seconds `round` and `wait` stay before saying STILL RUNNING
QUOTE_CAP = 12000                                          # characters of one answer shown to the other voices
CHILDREN, CHILD_LOCK = set(), threading.RLock()      # re-entrant: the signal handler may interrupt its holder


# The called program gets its own process group and is killed when the worker dies, WITHOUT Python's preexec_fn (which
# Python documents as unsafe when threads start processes, and the worker starts them from threads): the group comes
# from Popen(process_group=0), the "die with the parent" flag from util-linux `setpriv`, which sets it and then runs
# the program. Without setpriv the program still gets its group; only the kill -9 case is then uncovered.
SETPRIV = shutil.which('setpriv')


def kill_children(*_):
    with CHILD_LOCK:
        for pid in list(CHILDREN):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
    if _:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os._exit(1)


def die(msg, code=2):
    print(msg, file=sys.stderr)
    sys.exit(code)


def child_env():
    env = dict(os.environ, MAD_COUNCIL='1')                # a called program cannot start its own council
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT'):
        env.pop(key, None)                                   # subscription plans only, never an API key
    if os.environ.get('MAD_CLAUDE_CONFIG_DIR'):              # a second Claude account: name its config folder
        env['CLAUDE_CONFIG_DIR'] = os.environ['MAD_CLAUDE_CONFIG_DIR']
    return env


def claude_home():
    return Path(os.environ.get('MAD_CLAUDE_CONFIG_DIR') or os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')


def agy_model(model, effort):
    """Antigravity names carry the effort: gemini-4-neon + medium -> gemini-4-neon-medium"""
    return model if re.search(r'-(low|medium|high|xhigh)$', model) else f'{model}-{effort}'


def command(program, model, effort, prompt, resume=None, ping=False, turns=None):
    """(argv, stdin text or None, cwd) for one read-only background turn"""
    if program == 'claude':
        cmd = ['claude', '-p', '--model', model, '--effort', effort, '--output-format', 'json',
               '--settings', '{"disableAllHooks":true}']
        if ping:
            cmd += ['--tools', '', '--system-prompt', 'Reply with the single word OK.', '--setting-sources', 'user',
                    '--disable-slash-commands', '--no-session-persistence', '--max-turns', '1']
        else:
            cmd += ['--permission-mode', 'plan', '--disallowedTools', 'Edit,Write,NotebookEdit,Agent',
                    '--max-turns', str(turns or CONFIG['claude_max_turns'])]
            if resume:
                cmd += ['--resume', resume]
        return cmd + [prompt], None, None if ping else str(ROOT)
    if program == 'codex':
        tail = ['--ignore-user-config', '--skip-git-repo-check', '-m', model,
                '-c', f'model_reasoning_effort="{effort}"', '--json']
        if resume:
            cmd = ['codex', 'exec', 'resume', resume] + tail + ['-c', 'sandbox_mode="read-only"', '-']
        else:
            cmd = ['codex', 'exec'] + tail + ['-s', 'read-only'] + (['--ephemeral'] if ping else ['-C', str(ROOT)]) + ['-']
        return cmd, prompt, None if ping else str(ROOT)
    # Antigravity is called from OUTSIDE the workspace: inside it, the project's hooks treat the called
    # conversation as a work session and, at handoff pressure, tell it to create a successor (seen live
    # 2026-11-25, session.py "not state and auto_research"). Outside, the hooks do not load; reading the
    # project is allowed for this one call by a session-only setting.
    AGY_HOME.mkdir(parents=True, exist_ok=True)
    cmd = ['agy', '--model', agy_model(model, effort), '--output-format', 'json']
    cmd += ['--disable-slash-commands'] if ping else ['--mode', 'plan', '--settings', AGY_READ_ONLY]
    if resume:
        cmd += ['--conversation', resume]
    return cmd + ['-p=' + prompt], None, str(AGY_HOME)


def parse(program, out):
    """(answer text, conversation id, tokens dict, error text) from one program's output. The error text holds the
    program's own words only, never its dumped numbers: a token count of 429 must not read as "too many requests"."""
    text = conv = err = None
    tokens, done = {}, False
    try:
        if program == 'codex':
            for line in out.splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get('type') == 'thread.started':
                    conv = ev.get('thread_id')
                elif ev.get('type') == 'item.completed' and (ev.get('item') or {}).get('type') == 'agent_message':
                    text = ev['item'].get('text')
                elif ev.get('type') == 'turn.completed':
                    done = True
                    u = ev.get('usage') or {}
                    tokens = {'input': u.get('input_tokens', 0), 'cached': u.get('cached_input_tokens', 0),
                              'output': u.get('output_tokens', 0)}
                elif ev.get('type') in ('error', 'turn.failed'):
                    e = ev.get('error') if isinstance(ev.get('error'), dict) else {}
                    err = f"{ev['type']}: {e.get('message') or ev.get('message') or 'no message'}"[:600]
            if text and done and not (err or '').startswith('turn.failed'):
                err = None                                  # an "error" event followed by a completed turn was a reconnect
        else:
            d = json.loads(out)
            if not isinstance(d, dict):
                return None, None, {}, 'unreadable output: ' + out[:400]
            u = d.get('usage') if isinstance(d.get('usage'), dict) else {}
            if program == 'claude':
                conv, text = d.get('session_id'), d.get('result')
                tokens = {'input': u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0),
                          'cached': u.get('cache_read_input_tokens', 0), 'output': u.get('output_tokens', 0)}
                if d.get('is_error') or d.get('api_error_status') or str(d.get('subtype') or '').startswith('error'):
                    err = f"{d.get('api_error_status') or ''} {d.get('subtype') or ''} {text or ''}".strip()[:600] or 'error'
            else:
                conv, text = d.get('conversation_id'), d.get('response')
                tokens = {'input': u.get('input_tokens', 0), 'cached': u.get('cache_read_tokens', 0),
                          'output': u.get('output_tokens', 0)}
                denied = d.get('denied_actions') if not (text or '').strip() else None
                if d.get('status') != 'SUCCESS' or denied:
                    err = (f"status {d.get('status')}: {d.get('error') or ''}" + (
                        f" refused action: {', '.join(str(x.get('display_name') or x.get('action')) for x in denied if isinstance(x, dict))}"
                        if denied else '')).strip()[:600]
        if text is not None and not isinstance(text, str):
            text = str(text)
    except Exception as e:                                  # whatever the program printed, the round goes on
        err = f'unreadable output ({type(e).__name__}): ' + out[:400]
    return text, conv, tokens, err


def call(program, model, effort, prompt, timeout, resume=None, ping=False, log=None, turns=None):
    """one turn; returns dict(ok, text, conversation, tokens, kind, error)"""
    cmd, stdin, cwd = command(program, model, effort, prompt, resume, ping, turns)
    try:
        # Its own process group: on a timeout the program AND everything it started are killed, so a hung helper
        # process holding the output pipe cannot keep the council waiting past the time limit.
        if not shutil.which(cmd[0]):
            raise FileNotFoundError(cmd[0])                 # checked here: with setpriv in front, Popen would not notice
        full = ([SETPRIV, '--pdeathsig', 'KILL'] if SETPRIV else []) + cmd
        p = subprocess.Popen(full, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, cwd=cwd, env=child_env(), process_group=0)
        with CHILD_LOCK:
            CHILDREN.add(p.pid)
        try:
            out, errtext = p.communicate(stdin, timeout=timeout)
            code = p.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                out, _ = p.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                out = ''
            out, errtext, code = out or '', f'no answer within {timeout} s', -1
        finally:
            with CHILD_LOCK:
                CHILDREN.discard(p.pid)
    except FileNotFoundError:
        out, errtext, code = '', f'{program} is not installed', -2
    except OSError as e:                                    # e.g. a prompt too long for the command line
        out, errtext, code = '', f'{program} could not be started: {e}', -2
    if log:
        with open(log, 'a') as fh:
            fh.write(f'$ {" ".join(cmd[:8])} ...\nexit {code}\n--- out\n{out}\n--- err\n{errtext}\n\n')
    text, conv, tokens, err = parse(program, out) if out.strip() else (None, None, {}, None)
    if code == 0 and text and text.strip() and not err:
        return {'ok': True, 'text': text.strip(), 'conversation': conv, 'tokens': tokens}
    said = ' '.join(x for x in (err, errtext[-800:]) if x).strip()         # the program's own error words
    blob = said or (out[-400:].strip() if not text else '') or f'exit {code}, no answer'
    kind = ('timeout' if code == -1 else 'missing' if code == -2 else 'steps' if 'error_max_turns' in said else 'limit' if LIMIT.search(said)
            else 'login' if AUTH.search(said) else 'failed')
    return {'ok': False, 'kind': kind, 'error': blob[:700], 'conversation': conv, 'tokens': tokens}


# ---------------------------------------------------------------- status: what is available now

def codex_plan_use():
    """the Codex plan use from its newest session log: [(percent used, window in hours), ...], [] if unknown.
    Since 2026-11 the log carries one weekly window ("secondary" is null); older logs carried two."""
    home = os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex')
    files = sorted(glob.glob(os.path.join(home, 'sessions', '**', 'rollout-*.jsonl'), recursive=True),
                   key=os.path.getmtime)[-20:][::-1]
    for f in files:
        with open(f, 'rb') as fh:
            fh.seek(max(0, os.path.getsize(f) - 400000))    # the newest figures are at the end; logs can be very large
            blocks = re.findall(r'"rate_limits":(\{.*?\})\}\}\s*$', fh.read().decode(errors='replace'), re.M)
        if blocks:
            got = re.findall(r'\{"used_percent":([0-9.]+),"window_minutes":([0-9]+)', blocks[-1])
            if got:
                return [(float(p), int(m) / 60) for p, m in got]
    return []


def listed(program):
    """model names the program itself lists now (None when the list cannot be read)"""
    try:
        if program == 'codex':
            d = json.loads(Path(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), 'models_cache.json').read_text())
            return {m['slug'] for m in d['models'] if m.get('visibility') == 'list'} or None
        if program == 'agy':
            r = subprocess.run(['agy', 'models'], capture_output=True, text=True, timeout=20, env=child_env())
            names = {re.sub(r'-(low|medium|high|xhigh)$', '', l.split('\t')[0]) for l in r.stdout.splitlines() if '\t' in l}
            return names if r.returncode == 0 and names else None    # logged out or no network: unknown, not "none"
        if program == 'claude':
            return set(CONFIG['models']['claude'])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def status(host):
    jobs, result = {}, {p: [] for p in PROGRAMS}
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for program in PROGRAMS:
            if program == host:                             # its voice is this session, on whatever model it runs
                continue
            have = listed(program)
            for model in CONFIG['models'][program]:
                if have is not None and model not in have:
                    result[program].append({'model': model, 'ok': False, 'kind': 'not offered', 'error': 'not in the program\'s model list'})
                    continue
                jobs[ex.submit(call, program, model, 'low', 'Reply with the single word OK.', 75, None, True)] = (program, model)
        got = {}
        for f in concurrent.futures.as_completed(jobs):
            try:
                got[jobs[f]] = f.result()
            except Exception as e:                           # one odd answer must not lose the whole list
                got[jobs[f]] = {'ok': False, 'kind': 'failed', 'error': f'{type(e).__name__}: {e}'}
    for program in PROGRAMS:
        for model in CONFIG['models'][program]:
            if (program, model) in got:
                r = got[(program, model)]
                result[program].append({'model': model, 'ok': r['ok'], 'kind': r.get('kind'), 'error': r.get('error')})
        result[program].sort(key=lambda r: CONFIG['models'][program].index(r['model']))
    use = codex_plan_use()
    print('MODELS, best for an investigation first (checked now with one tiny call each):')
    for program in PROGRAMS:
        if program == host:
            print(f'  {NAMES[program]} — this session is its voice, on the model this session runs (not checked, not changed)')
            continue
        print(f'  {NAMES[program]}')
        for r in result[program]:
            print(f"    {'available    ' if r['ok'] else 'NOT available'} {r['model']}" + ('' if r['ok'] else f"  [{r['kind']}] {(r['error'] or '')[:160]}"))
    print('  Codex plan used: ' + ('unknown (not in its session logs)' if not use else ', '.join(
        f"{p:.0f}% of the {'week' if h >= 168 else f'{h:.0f}-hour window'}" for p, h in use)))
    best = {p: 'session' if p == host else next((r['model'] for r in result[p] if r['ok']), None) for p in PROGRAMS}
    second = {p: 'session' if p == host else next((r['model'] for r in [x for x in result[p] if x['ok']][1:]), best[p])
              for p in PROGRAMS}
    fmt = lambda s: ','.join(f'{p}={m}' for p, m in s.items() if m)
    missing = [NAMES[p] for p in PROGRAMS if not best[p]]
    print('SETUPS to offer the owner (the owner chooses; add --effort low|medium|high):')
    print(f'  A  strongest available: {fmt(best)}')
    if second != best:
        print(f'  B  one step cheaper:    {fmt(second)}')
    if missing:
        print(f'  NOTE: no model of {", ".join(missing)} answers now — ask the owner: continue without it, or wait?')
    if sum(1 for p in PROGRAMS if best[p]) < 2:
        print('  A council needs at least two programs; it cannot start now.')
    if not any(m for p, m in best.items() if p != host):
        print('  Nothing answered at all: this usually means the script ran inside a sandbox (no network, read-only home), '
              'not that every plan is at its limit. In Codex, run it outside the sandbox with the owner\'s approval of the command.')
    return 0


# ---------------------------------------------------------------- a run

def load(run):
    p = Path(run) / 'state.json'
    if not p.is_file():
        die(f'no council run at {run}')
    st = json.loads(p.read_text())
    for key, default in (('conversations', {}), ('tokens', []), ('verdicts', {}), ('setup', {}), ('effort', 'low'), ('round', 1)):
        st.setdefault(key, default)                         # a state written by an older script
    st.setdefault('active', [x for x in PROGRAMS if x in st['setup']])
    return st


def save(run, st):
    tmp = Path(run) / 'state.json.tmp'
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(Path(run) / 'state.json')


def answer_path(run, rnd, program):
    return Path(run) / f'round{rnd}-{program}.md'


def quote(path):
    """an answer as shown to the other voices: capped, so one long answer cannot swell every later prompt"""
    text = Path(path).read_text().strip()
    if len(text) <= QUOTE_CAP:
        return text
    head, tail = QUOTE_CAP * 2 // 3, QUOTE_CAP // 3          # the end holds the conclusion and the verdict: keep it
    return (text[:head] + f'\n[... cut: the answer ran to {len(text)} characters; the full text is {path} ...]\n' + text[-tail:])


def others_text(run, rnd, program, st):
    parts = []
    for p in st['active']:
        f = answer_path(run, rnd, p)
        if p != program and f.is_file():
            parts.append(f'===== {NAMES[p]}, round {rnd} =====\n{quote(f)}\n')
    return '\n'.join(parts)


def prompt_for(run, st, rnd, program):
    words = CONFIG['effort'][st['effort']]['words']
    head = (f"You are {NAMES[program]}, one of {len(st['active'])} voices in a council "
            f"({', '.join(NAMES[p] for p in st['active'])}). The council only reads and reasons: do not edit files, "
            "do not run tests, builds or the application, do not bind a continuity session, do not start helpers or another "
            "council, do not ask the owner anything. " + f"The project is {ROOT}. " + (
            f"Its rules are {CONFIG['project_rules']}. " if CONFIG.get('project_rules') else '') +
            "Every claim that matters names its source: file and line, or a saved measurement. "
            "Say plainly what you did not check. ")
    if program == 'agy':
        head += ("IMPORTANT for your tools: read files, and line ranges of files, with your file-reading tool; list and search "
                 "with ls, rg and git ls-files (there is no find, sed or awk). The only shell commands you may run "
                 f"are, one plain command at a time, no pipes, no redirection, no &&: {', '.join(AGY_COMMANDS)}. Any other "
                 f"command is refused and ends your turn with NO answer, so never try one. Your working folder is NOT the "
                 f"repository: write every git command as  git -C {ROOT} <log|show|diff|status|blame|grep|ls-files|rev-parse> ...  ")
    if rnd == 1:
        return (head + f"ROUND 1 — your own answer; you do not see the others yet. At most {words} words. Give: your "
                "conclusion; the evidence with sources; what you could not check and the one check that would settle "
                "it.\n\n===== QUESTION =====\n" + (Path(run) / 'question.md').read_text())
    if rnd == 2:
        host = NAMES[st['host']]
        return (head + f"ROUND 2 — cross-check. Below are the other voices' round-1 answers, and then {host}'s own "
                f"round-2 cross-check, which corrects its round-1 answer and ends with a PROPOSED COMMON CONCLUSION. At "
                f"most {words} words. For each claim that could change the conclusion write AGREE or DISAGREE with your "
                "evidence; open the cited source yourself before agreeing. Say where your own round-1 answer was wrong. "
                "The verdict is about the PROPOSED COMMON CONCLUSION as corrected, not about anyone's round-1 wording: "
                "end with one line 'VERDICT: AGREE' if you accept it as written, or 'VERDICT: DISAGREE' followed by the "
                "exact sentence of it you reject and why.\n\n" + others_text(run, 1, program, st) +
                f"\n===== {host}, round 2: cross-check and PROPOSED COMMON CONCLUSION =====\n" +
                quote(answer_path(run, 2, st['host'])))
    return (head + f"ROUND 3 — the joint solution. Below is the draft written by {NAMES[st['host']]} after the "
            f"cross-check, and the other round-2 answers. At most {words} words. Check the draft against the evidence. "
            "End with one line: 'VERDICT: SIGN' if you put your name to it as written, or 'VERDICT: DISPUTE' followed "
            "by the exact sentence you reject, why, and the one check that would settle it.\n\n===== JOINT DRAFT =====\n"
            + quote(answer_path(run, 3, st['host'])) + '\n\n' + others_text(run, 2, program, st))


def verdict(text, rnd=2):
    """the last verdict in the text, in the words of that round (a voice that writes AGREE in round 3 has signed)"""
    m = re.findall(r'^[\s>*_`#-]*VERDICT[\s*_`:\u2014-]*\b(AGREE|DISAGREE|SIGN|DISPUTE)\b', text or '', re.I | re.M)
    if not m:                                              # only a line that STARTS with it: a quoted verdict is not one
        return 'NONE'
    yes = m[-1].upper() in ('AGREE', 'SIGN')
    return ('SIGN' if yes else 'DISPUTE') if rnd == 3 else ('AGREE' if yes else 'DISAGREE')


def one_voice(run, st, rnd, p):
    """one program's answer for this round: a second try after a failure that a second try can cure, then give up"""
    eff = CONFIG['effort'][st['effort']]
    log = str(Path(run) / f'round{rnd}-{p}.log')
    prompt, tries = prompt_for(run, st, rnd, p), []
    turns = eff.get('claude_turns')
    r = call(p, st['setup'][p], eff['reasoning'], prompt, eff['timeout'], st['conversations'].get(p), False, log, turns)
    tries.append(r)
    if not r['ok'] and r['kind'] in ('failed', 'steps'):  # not after a time-out, a limit or a missing login: those repeat
        conv = r.get('conversation') or st['conversations'].get(p)
        note = STEPS_NOTE if r['kind'] == 'steps' else RETRY_NOTE
        r = call(p, st['setup'][p], eff['reasoning'], note + prompt, eff['timeout'] // 2, conv, False, log, 12)
        tries.append(r)
    return r, tries


WHY = {'limit': 'reached its limit', 'timeout': 'did not answer in time', 'login': 'is not logged in',
       'steps': 'used all its steps without giving an answer', 'missing': 'could not be started'}


def run_round(run, st):
    """Never stops on a silent program (by design): it is tried, tried once more where that can help, then left
    out of the rest of the council; the council goes on with the voices it has and the result names who is missing."""
    rnd, eff = st['round'], CONFIG['effort'][st['effort']]
    st.pop('paused', None)                                  # runs paused by the older script: just try them again
    todo = [p for p in st['active'] if p != st['host'] and not answer_path(run, rnd, p).is_file()]
    lost = []
    with concurrent.futures.ThreadPoolExecutor(len(todo) or 1) as ex:
        jobs = {ex.submit(one_voice, run, st, rnd, p): p for p in todo}
        for f in concurrent.futures.as_completed(jobs):
            p = jobs[f]
            try:
                r, tries = f.result()
            except Exception as e:                           # a fault of this script must not stop the other voices
                r = {'ok': False, 'kind': 'failed', 'error': f'{type(e).__name__}: {e}'}
                tries = [r]
            for x in tries:
                if x.get('tokens'):
                    st['tokens'].append({'round': rnd, 'program': p, 'conversation': x.get('conversation'), **x['tokens']})
            if r.get('conversation'):
                st['conversations'][p] = r['conversation']
            if r['ok']:
                answer_path(run, rnd, p).write_text(r['text'] + '\n')
            else:
                st['active'].remove(p)
                st.setdefault('dropped', []).append({'program': p, 'round': rnd, 'kind': r['kind'], 'error': r['error'],
                                                     'tries': len(tries)})
                lost.append((p, r, len(tries)))
            save(run, st)
    for p, r, n in lost:
        print(f"LEFT OUT: {NAMES[p]} {WHY.get(r['kind'], 'gave no answer')} in round {rnd} "
              f"({'tried twice' if n > 1 else 'tried once'}); the council continues without it. Its message: {r['error'][:300]}")
    if len(st['active']) < 2:
        st['done'] = f'stopped in round {rnd}: no other program answered'
        save(run, st)
        print(f"DONE without a council: only {NAMES[st['host']]} is left. Report this to the owner with the messages above "
              "and what was saved; your own answer is one program's reading, not a council's.")
        print(tokens_line(st))
        print(END_MARK.format(rnd))
        return 0
    verdicts = {p: verdict(answer_path(run, rnd, p).read_text(), rnd) for p in st['active']
                if not (rnd == 3 and p == st['host'])} if rnd > 1 else {}      # the host's round-3 text is the draft itself
    for p, v in verdicts.items():
        if v == 'NONE':
            print(f"NOTE: {NAMES[p]} ended round {rnd} without a VERDICT line; that counts as not agreeing. Read its answer.")
    st['verdicts'][str(rnd)] = verdicts
    for p in st['active']:
        if p != st['host']:
            print(f'\n===== {NAMES[p]}, round {rnd} ({answer_path(run, rnd, p)}) =====\n{answer_path(run, rnd, p).read_text().strip()}')
    print()
    if rnd == 1:
        st['round'], nxt = 2, ('NEXT: open the sources the others cite, then write your own cross-check: AGREE/DISAGREE per '
                               'claim, where your round 1 was wrong, then a paragraph headed "PROPOSED COMMON CONCLUSION", '
                               'then VERDICT: AGREE (you stand by that conclusion) or VERDICT: DISAGREE. The others will '
                               'judge that conclusion. Hand it in with: round --run ... --answer FILE')
    elif rnd == 2 and all(v == 'AGREE' for v in verdicts.values()):
        st['done'], nxt = 'agreed in round 2', 'DONE: all voices that answered agree. Write the report (COUNCIL.md, "The report").'
    elif rnd == 2 and eff['rounds'] >= 3:
        st['round'], nxt = 3, (f'NEXT: verdicts {verdicts}. Write the joint draft (one solution, or the split with the '
                               'one check that settles it), and hand it in with: round --run ... --answer FILE')
    elif rnd == 2:
        st['done'], nxt = 'split after round 2 (this effort has two rounds)', (
            f'DONE with a split: verdicts {verdicts}. Report the split and the check that settles it. This council is '
            'finished and cannot get a third round; a new council at medium or high effort needs the owner\'s yes.')
    else:
        signed = all(v == 'SIGN' for v in verdicts.values())
        st['done'] = 'joint solution signed' if signed else 'split after round 3'
        nxt = f"DONE: {st['done']}; verdicts {verdicts}. Write the report (COUNCIL.md, \"The report\")."
    save(run, st)
    print(nxt)
    if st.get('dropped'):
        print('MISSING from this council — name it in the report to the owner: ' + '; '.join(
            f"{NAMES[d['program']]} {WHY.get(d['kind'], 'gave no answer')} in round {d['round']}" for d in st['dropped'])
            + f". The result is the reading of {' + '.join(NAMES[p] for p in st['active'])} only.")
    print(tokens_line(st))
    print(END_MARK.format(rnd))
    return 0


def tokens_line(st):
    """Claude reports each answer's own tokens; Codex and Antigravity report a RUNNING TOTAL of the conversation
    (measured 2026-11-25: a one-word turn on an old conversation returned the old figures plus a few tokens), so for
    them the last figure of each conversation counts, not the sum."""
    tot, last = {}, {}
    for t in st['tokens']:
        if t['program'] == 'claude':
            d = tot.setdefault('claude', {'input': 0, 'cached': 0, 'output': 0})
            for k in d:
                d[k] += t.get(k, 0)
        else:
            last[(t['program'], t.get('conversation'))] = t
    for (p, _), t in last.items():
        d = tot.setdefault(p, {'input': 0, 'cached': 0, 'output': 0})
        for k in d:
            d[k] += t.get(k, 0)
    if not tot:
        return "TOKENS: none counted (the host session's own are never counted)."
    how = {'claude': 'new input {input}, re-read from cache {cached}, output {output}',
           'codex': 'input {input}, of it re-read from cache {cached}, output {output}',
           'agy': 'new input {input}, re-read from cache {cached}, output {output}'}
    cut = any(d.get('kind') == 'timeout' for d in st.get('dropped', []))
    return "TOKENS so far (the host session's own are not counted" + (
        '; a call that was cut off at the time limit reports nothing and is not in the count' if cut else '') + '): ' + '; '.join(
        NAMES[p] + ' ' + how[p].format(**d) for p, d in tot.items())


def start(a):
    if os.environ.get('MAD_COUNCIL'):
        die('REFUSED: a program called into a council cannot start its own council.')
    if a.host not in ('claude', 'codex'):
        die('REFUSED: the council starts only from Claude or Codex .')
    if not (a.owner_approval or '').strip():
        die('REFUSED: a council starts only after the owner approved this run. Pass the owner\'s words in --owner-approval.')
    try:
        setup = {k.strip(): v.strip() for k, v in (x.split('=', 1) for x in a.setup.split(',') if x.strip())}
    except ValueError:
        die('--setup is written program=model, comma separated, e.g. for host claude: claude=session,codex=gpt-6.2-astra,agy=gemini-4-neon')
    if any(not v for v in setup.values()):
        die('--setup: every program needs a model name')
    if any(p not in PROGRAMS for p in setup) or a.host not in setup or len(setup) < 2:
        die(f'--setup needs the host and at least one other of {PROGRAMS}, e.g. for host claude: '
            'claude=session,codex=gpt-6.2-astra,agy=gemini-4-neon')
    if a.effort not in CONFIG['effort']:
        die(f"--effort is one of {list(CONFIG['effort'])}")
    for prog, model in setup.items():
        if prog != a.host and model == 'session':
            die(f"--setup: 'session' is only for the host ({a.host}); give {NAMES[prog]} a model name")
        have = None if prog == a.host else listed(prog)
        if prog == 'claude' and model.startswith('claude-'):
            continue                                        # a full model id
        if have and re.sub(r'-(low|medium|high|xhigh)$', '', model) not in have and model not in have:
            die(f"--setup: {NAMES[prog]} has no model '{model}'. It lists: {', '.join(sorted(have))}")
    try:
        q = Path(a.question).read_text()
    except OSError as e:
        die(f'the question file cannot be read: {e.strerror}: {a.question}')
    if not q.strip():
        die('the question file is empty')
    if len(q.split()) > CONFIG['question_words']:
        die(f"the question packet is over {CONFIG['question_words']} words; name files to read instead of pasting them")
    run = RUNS / (datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + re.sub(r'[^a-z0-9]+', '-', a.name.lower()).strip('-')[:40])
    if run.exists():
        run = Path(f'{run}-{os.getpid()}')
    try:
        run.mkdir(parents=True)
        (run / 'question.md').write_text(q)
    except OSError as e:
        die(f'the run folder cannot be made ({e.strerror}: {run}). In Codex, run this command outside the sandbox with the '
            'owner\'s approval.')
    st = {'host': a.host, 'setup': setup, 'active': [p for p in PROGRAMS if p in setup], 'effort': a.effort, 'round': 1,
          'owner_approval': a.owner_approval, 'started': datetime.datetime.now().isoformat(timespec='seconds'),
          'conversations': {}, 'tokens': [], 'verdicts': {}}
    save(run, st)
    print(f'RUN {run}\nNEXT: write your own round-1 answer WITHOUT calling the others first, then: round --run {run} --answer FILE')
    return 0


def worker_alive(run):
    """True while this council's round is running, False when it is not, None when that cannot be told from here.
    The worker holds a lock on <run>/worker.lock for its whole life. A lock is visible from inside a sandbox; the
    process list is not (seen live 2026-11-25: `wait` in Codex's sandbox said a running round had stopped)."""
    try:
        with open(Path(run) / 'worker.lock') as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return None


def spawn_worker(run, st):
    """The calls run detached: a round at medium or high effort can outlast the ten minutes a session's own command may
    run, and a session that loses patience must be able to come back without anything being called twice or lost."""
    out = Path(run) / f"round{st['round']}.out"
    st['last_out'] = out.name
    save(run, st)
    lock = open(Path(run) / 'worker.lock', 'w')
    fcntl.flock(lock, fcntl.LOCK_EX)                        # handed to the worker, which keeps it until it exits
    try:
        with open(out, 'w') as fh:
            p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '_work', '--run', str(Path(run).resolve()),
                                  '--lockfd', str(lock.fileno())], stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                 start_new_session=True, pass_fds=(lock.fileno(),))
    except OSError as e:
        lock.close()
        die(f"the round could not be started ({e.strerror}). Your answer is saved; call:  round --run {run}   (without --answer)")
    lock.close()                                            # the lock lives on in the worker's copy
    (Path(run) / 'worker.pid').write_text(str(p.pid))


def work(a):
    """the detached worker: one round's calls"""
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, kill_children)                    # stopped from outside: take the called programs with it
    sys.stdout.reconfigure(line_buffering=True)             # a killed worker must not lose the lines it already printed
    try:
        return run_round(a.run, load(a.run))
    except Exception as e:
        print(f'COUNCIL SCRIPT ERROR in this round: {type(e).__name__}: {e}. The answers already received are saved; '
              f'call: round --run {a.run}   (without --answer) to run what is missing.')
        return 1
    finally:
        kill_children()
        sys.stdout.flush()
        try:
            (Path(a.run) / 'worker.pid').unlink()
        except OSError:
            pass


def wait_for(run, seconds):
    """wait for the running round; print its result, or say that it is still running"""
    began = time.time()
    while worker_alive(run) and time.time() - began < seconds:
        time.sleep(1)
    st = load(run)
    out = Path(run) / st.get('last_out', '')
    alive = worker_alive(run)
    if alive is None:
        print(f'CANNOT TELL from here whether round {st["round"]} is still running (the run folder cannot be opened; in Codex '
              f'this command may be inside the sandbox). Do NOT hand anything in again. Run outside the sandbox:  wait --run {run}')
        return 0
    if alive:
        rnd, eff = st['round'], CONFIG['effort'][st['effort']]
        got = [NAMES[p] for p in st['active'] if p != st['host'] and answer_path(run, rnd, p).is_file()]
        left = [NAMES[p] for p in st['active'] if p != st['host'] and not answer_path(run, rnd, p).is_file()]
        print(f"STILL RUNNING: round {rnd}. Answered: {', '.join(got) or 'nobody yet'}. Waiting for: {', '.join(left) or 'the result'} "
              f"(each has at most {max(1, round(eff['timeout'] / 60))} minutes, plus half of that for one second try). Nothing is lost. "
              f"Call:  wait --run {run}   Do not hand the answer in again and do not start another council.")
        return 0
    if not out.is_file():
        print('No round has run yet in this council.')
        return 0
    text = out.read_text()
    print(text, end='' if text.endswith('\n') else '\n')
    if not text.rstrip().endswith('--') or '-- end of round ' not in text.rstrip().splitlines()[-1]:
        printed = int(re.sub(r'\D', '', out.name) or 0)
        if st.get('done') or st['round'] > printed:        # the state was saved before the printing was cut
            print(f"Round {printed} FINISHED and is saved, but its printed result above was cut off. Read the answers with: "
                  f"show --run {run}" + ('' if st.get('done') else f"   then hand in round {st['round']} as usual."))
        else:
            print(f'The round did not finish (its worker was stopped). The answers already received are saved; call: '
                  f'round --run {run}   (without --answer) to run what is missing.')
    return 0


def round_(a):
    # one hand-in at a time: two calls in the same second must not both start the round's calls
    try:
        lock = open(Path(a.run) / 'lock', 'w')
    except FileNotFoundError:
        die(f'no council run at {a.run}')
    except OSError as e:
        die(f'the run folder cannot be written from here ({e.strerror}). In Codex, run this command outside the sandbox '
            'with the owner\'s approval; nothing was handed in.')
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        st = load(a.run)
        if st.get('done'):
            die(f"this council is finished: {st['done']}")
        rnd = st['round']
        if a.drop or a.retry:
            die('--drop and --retry are gone: a program that gives no answer is left out automatically and the council '
                'continues. Hand in the answer with --answer FILE.')
        alive = worker_alive(a.run)
        if alive is None:
            die('cannot tell whether a round is running; run this command outside the sandbox')
        mine = answer_path(a.run, rnd, st['host'])
        for _ in range(20):                                 # a round that has printed its result may need a moment to exit
            if not (alive and a.answer and not mine.is_file()):
                break
            time.sleep(0.5)
            alive, st = worker_alive(a.run), load(a.run)
            rnd = st['round']
            mine = answer_path(a.run, rnd, st['host'])
        if st.get('done'):
            die(f"this council is finished: {st['done']}")
        if alive:
            if a.answer:
                print(f'Round {rnd} is already running; the file was NOT handed in again.')
        else:
            if a.answer:
                try:
                    text = Path(a.answer).read_text().strip()
                except OSError as e:
                    die(f'the answer file cannot be read: {e.strerror}: {a.answer}')
                if not text:
                    die('the answer file is empty')
                answered = [NAMES[x] for x in st['active'] if x != st['host'] and answer_path(a.run, rnd, x).is_file()]
                if answered and mine.is_file() and mine.read_text().strip() != text:
                    die(f"round {rnd} was interrupted after {', '.join(answered)} had answered your earlier text, so that text "
                        f"stays. Call:  round --run {a.run}   (without --answer) to run what is missing.")
                if rnd == 2 and verdict(text) == 'NONE':
                    die("the round-2 answer must end with 'VERDICT: AGREE' or 'VERDICT: DISAGREE ...'")
                if rnd == 2 and not re.search(r'PROPOSED\s+COMMON\s+CONCLUSION', text, re.I):
                    die('the round-2 answer needs a paragraph headed "PROPOSED COMMON CONCLUSION": the other voices give '
                        'their verdict on that paragraph')
                answer_path(a.run, rnd, st['host']).write_text(text + '\n')
            elif not answer_path(a.run, rnd, st['host']).is_file():
                die("hand in the host's own answer for this round with --answer FILE")
            spawn_worker(a.run, st)                         # with no --answer: the missing calls of an interrupted round
    return wait_for(a.run, a.wait)


def wait_(a):
    return wait_for(a.run, a.wait)


def show(a):
    st = load(a.run)
    print(json.dumps({k: st[k] for k in st if k not in ('tokens',)}, indent=1))
    for f in sorted(Path(a.run).glob('round*-*.md')):
        print(f'\n===== {f.name} =====\n{f.read_text().strip()}')
    print('\n' + tokens_line(st))
    return 0


PATH_RX = re.compile(r'(?<![\w.-])/(?:home|tmp|media|mnt|etc|var|usr|opt|root)/[\w./+-]*')


def opened(program, st, run):
    """(number of tool calls, paths named in them, git commands run) for one called voice, read from the program's
    OWN record of the conversation; None when that record is not found. A path named in a command counts as opened:
    the list is the outer limit of what the voice read, not proof that each file was read."""
    conv = (st.get('conversations') or {}).get(program)
    texts = []
    if program == 'codex':                                  # the round logs hold every command Codex ran
        logs = sorted(run.glob('round*-codex.log'))
        if not logs:
            return None
        for f in logs:
            for line in f.read_text(errors='replace').splitlines():
                try:
                    it = (json.loads(line).get('item') or {})
                except (ValueError, AttributeError):
                    continue
                if isinstance(it, dict) and it.get('type') == 'command_execution' and it.get('command'):
                    texts.append(str(it['command']))
    elif program == 'claude':
        found = glob.glob(str(claude_home() / 'projects/*' / f'{conv}.jsonl')) if conv else []
        if not found:
            return None
        for line in Path(found[0]).read_text(errors='replace').splitlines():
            try:
                c = (json.loads(line).get('message') or {}).get('content')
            except (ValueError, AttributeError):
                continue
            for x in c if isinstance(c, list) else []:
                if isinstance(x, dict) and x.get('type') == 'tool_use':
                    texts.append(json.dumps(x.get('input')))
    else:
        f = Path.home() / '.gemini/antigravity-cli/brain' / str(conv) / '.system_generated/logs/transcript.jsonl'
        if not conv or not f.is_file():
            return None
        for line in f.read_text(errors='replace').splitlines():
            try:
                calls = json.loads(line).get('tool_calls')
            except (ValueError, AttributeError):
                continue
            for x in calls if isinstance(calls, list) else []:
                texts.append(json.dumps(x.get('args') if isinstance(x, dict) else x))
    paths, gits = set(), []
    for t in texts:
        t = t.replace('\\"', '"').replace('\\\\', '\\')
        paths.update(m.rstrip('.,:;)') for m in PATH_RX.findall(t))
        if re.search(r'\bgit\b', t) or '../' in t:            # history, or a relative path that climbs out of a folder
            gits.append(t[:200])
    return len(texts), sorted(paths), gits


def files(a):
    """which files each called voice named in its tool calls; with --inside DIR, what lies outside DIR"""
    run = Path(a.run)
    try:
        st = json.loads((run / 'state.json').read_text())
    except (OSError, ValueError):
        die(f'CANNOT TELL: no readable state.json in {run}')
    inside = [str(Path(d).resolve()) for d in (a.inside or [])] + [str(run.resolve())]
    lines = []
    for program in PROGRAMS:
        if program == st.get('host'):
            lines.append(f'{NAMES[program]}: the host session; its files are in its own conversation, not checked here')
            continue
        if program not in (st.get('setup') or {}) and program not in (st.get('conversations') or {}):
            continue
        got = opened(program, st, run)
        if got is None:
            lines.append(f'{NAMES[program]}: NO RECORD FOUND of its conversation; what it opened is NOT KNOWN')
            continue
        n, paths, gits = got
        out = [p for p in paths if not any(p == d or p.startswith(d + '/') for d in inside)] if a.inside else []
        lines.append(f'{NAMES[program]}: {n} tool calls, {len(paths)} different paths named' + (
            f', {len(out)} OUTSIDE the allowed folders' if a.inside else '') + (f', {len(gits)} git or ../ commands' if gits else ''))
        for p in (out if a.inside else paths)[:a.limit]:
            lines.append(f'    {p}')
        for g in gits[:5]:
            lines.append(f'    git or ../: {g}')
    text = '\n'.join(lines)
    try:
        (run / 'files-opened.txt').write_text(text + '\n')
    except OSError:
        pass
    print(text)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('status'); s.add_argument('--host', required=True, choices=('claude', 'codex'))
    s = sub.add_parser('start')
    s.add_argument('--host', required=True); s.add_argument('--question', required=True)
    s.add_argument('--setup', required=True); s.add_argument('--effort', default='low')
    s.add_argument('--owner-approval', default=''); s.add_argument('--name', default='council')
    s = sub.add_parser('round')
    s.add_argument('--run', required=True); s.add_argument('--answer')
    s.add_argument('--retry', action='store_true'); s.add_argument('--drop', choices=PROGRAMS)
    s.add_argument('--wait', type=int, default=WAIT)
    s = sub.add_parser('wait'); s.add_argument('--run', required=True); s.add_argument('--wait', type=int, default=WAIT)
    s = sub.add_parser('_work'); s.add_argument('--run', required=True); s.add_argument('--lockfd', type=int)
    s = sub.add_parser('show'); s.add_argument('--run', required=True)
    s = sub.add_parser('files'); s.add_argument('--run', required=True)
    s.add_argument('--inside', action='append'); s.add_argument('--limit', type=int, default=40)
    a = ap.parse_args()
    if a.cmd == 'status':
        if os.environ.get('MAD_COUNCIL'):
            die('REFUSED: a program called into a council cannot start its own council.')
        return status(a.host)
    return {'start': start, 'round': round_, 'wait': wait_, '_work': work, 'show': show, 'files': files}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
