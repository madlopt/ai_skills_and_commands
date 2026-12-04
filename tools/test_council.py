#!/usr/bin/env python3
"""Checks `council.py files` on made-up records of three called voices No program is called.
Run: python3 tools/test_council.py"""
import importlib.util, io, json, os, sys, tempfile, contextlib
from pathlib import Path

T = Path(tempfile.mkdtemp())
os.environ['HOME'] = str(T)
for key in ('CLAUDE_CONFIG_DIR', 'MAD_CLAUDE_CONFIG_DIR', 'MAD_PROJECT', 'MAD_STATE'):
    os.environ.pop(key, None)
spec = importlib.util.spec_from_file_location('council', Path(__file__).with_name('council.py'))
council = importlib.util.module_from_spec(spec); spec.loader.exec_module(council)
run = T / 'run'; run.mkdir()
ok = T / 'case/snapshot'
(run / 'state.json').write_text(json.dumps({'host': 'codex', 'setup': {'claude': 'fable', 'agy': 'x'},
                                            'conversations': {'claude': 'c1', 'agy': 'a1'}}))
f = T / '.claude/projects/p/c1.jsonl'; f.parent.mkdir(parents=True)
f.write_text('\n'.join(json.dumps({'message': {'content': [{'type': 'tool_use', 'input': i}]}}) for i in [
    {'file_path': f'{ok}/docs/a.md'}, {'command': f'cd {ok} && cat native/x.go'},
    {'command': 'cat /home/someone/secret/answer.md'}, {'command': f'cd {ok} && cat ../../later.md'}]) + '\n')
f = T / '.gemini/antigravity-cli/brain/a1/.system_generated/logs/transcript.jsonl'; f.parent.mkdir(parents=True)
f.write_text(json.dumps({'type': 'PLANNER_RESPONSE', 'tool_calls': [
    {'name': 'read_file', 'args': {'Path': f'"{ok}/docs/a.md"'}},
    {'name': 'run_command', 'args': {'CommandLine': f'"git -C {ok} log -1"'}}]}) + '\n')


def files(*inside):
    a = type('A', (), {'run': str(run), 'inside': list(inside) or None, 'limit': 40})()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        council.files(a)
    return out.getvalue()


wrong = []
got = files(str(ok))
for want in ('Claude: 4 tool calls', '1 OUTSIDE', '/home/someone/secret/answer.md', 'git or ../: ', 'later.md',
             'Gemini (Antigravity): 2 tool calls', '0 OUTSIDE', 'Codex: the host session'):
    if want not in got:
        wrong.append(('missing', want))
(run / 'state.json').write_text(json.dumps({'host': 'codex', 'setup': {'claude': 'fable'}, 'conversations': {'claude': 'gone'}}))
if 'NOT KNOWN' not in files(str(ok)):
    wrong.append('a missing record must read NOT KNOWN, never clean')
print('FAILED: ' + repr(wrong) + '\n' + got if wrong else 'ok: files opened by called voices, outside paths, git and ../, missing record')
sys.exit(1 if wrong else 0)
