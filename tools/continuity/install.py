#!/usr/bin/env python3
"""Install the continuity hooks for Claude Code and Codex; preserve unrelated settings and keep backups.

    python3 tools/continuity/install.py

It adds one command hook per lifecycle event (session start, tool use, compaction, stop) that runs
`tools/continuity/session.py hook`, and a status line for Claude when the project has none. Every changed file is
backed up first under <project>/.mad/continuity/install-backups/. Run it from the main checkout of the project,
after reading what it does. Antigravity needs its own hook adapter, which is not part of this package.
"""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import datetime
import json
import os
from pathlib import Path
import shutil
import shlex

from session import ROOT, STATE

# The folder the sessions are started in (default: the project; MAD_WORKSPACE for a folder above it).
WORKSPACE = Path(os.environ.get('MAD_WORKSPACE') or ROOT)
BACKUP = STATE / 'install-backups' / datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
MARK = 'tools/continuity/session.py hook'


def managed_command(command, workspace=WORKSPACE):
    # Set before expansion: VAR=value "$VAR"/hook expands the OLD value.
    return 'export CLAUDE_PROJECT_DIR=' + shlex.quote(str(workspace)) + '; ' + command


def save(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text() == content:
        return
    if path.exists():
        dest = BACKUP / str(path).lstrip('/')
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    path.write_text(content)
    print(path)


def install_codex():
    command = f'python3 {ROOT}/tools/continuity/session.py hook --engine codex'
    path = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'hooks.json'
    d = json.loads(path.read_text()) if path.exists() else {}
    hooks = d.setdefault('hooks', {})
    for event in ['SessionStart', 'PreToolUse', 'PostToolUse', 'PreCompact', 'Stop', 'Interrupt']:
        groups = hooks.setdefault(event, [])
        for group in groups:
            group['hooks'] = [h for h in group.get('hooks', []) if MARK + ' --engine codex' not in h.get('command', '')]
        groups[:] = [g for g in groups if g.get('hooks')]
        handler = {'type': 'command', 'command': command, 'timeout': 3 if event == 'Interrupt' else 15,
                   'statusMessage': 'Mad context continuity'}
        if event in ('SessionStart', 'PreToolUse', 'PostToolUse'):
            handler['additionalContextLimit'] = 800
        groups.append({'hooks': [handler]})
    save(path, json.dumps(d, indent=2) + '\n')


def install_claude():
    command = f'python3 {ROOT}/tools/continuity/session.py hook --engine claude'
    # Merge only continuity events; retain local guards, permissions and plugins.
    for path in dict.fromkeys([WORKSPACE / '.claude/settings.json', ROOT / '.claude/settings.json']):
        d = json.loads(path.read_text()) if path.exists() else {}
        h = d.setdefault('hooks', {})
        for event in ['SessionStart', 'PreToolUse', 'PostToolUse', 'PreCompact', 'Stop', 'StopFailure', 'SessionEnd']:
            groups = h.setdefault(event, [])
            for group in groups:
                group['hooks'] = [x for x in group.get('hooks', []) if MARK not in x.get('command', '')]
            groups[:] = [g for g in groups if g.get('hooks')]
            # Stop may start the next Claude session (worker.claude_bg_next waits up to 45 s).
            handler = {'type': 'command', 'command': command, 'timeout': 60 if event == 'Stop' else 15,
                       'statusMessage': 'Mad context continuity'}
            if event == 'PreCompact':
                # A crashed, timed-out or unparsable guard must still refuse compaction.
                handler['onFailure'] = 'block'
            groups.append({'hooks': [handler]})
        if not d.get('statusLine'):
            d['statusLine'] = {'type': 'command', 'command': f'sh {ROOT}/tools/continuity/statusline.sh'}
        save(path, json.dumps(d, indent=2) + '\n')
        if path == WORKSPACE / '.claude/settings.json':
            # The same rules and hooks for sessions the continuity worker starts in other worktrees: resolve hook
            # paths instead of relying on CLAUDE_PROJECT_DIR pointing at the workspace.
            managed = json.loads(json.dumps(d))
            allow = managed.setdefault('permissions', {}).setdefault('allow', [])
            entries = [f'Bash(python3 {ROOT}/tools/continuity/session.py {verb} *)' for verb in ('ready', 'status', 'packet')]
            entries += [f'Read({STATE}/sessions/**)', f'Bash(python3 {ROOT}/tools/continuity/session.py --help)']
            for entry in entries:
                if entry not in allow:
                    allow.append(entry)
            for groups in managed['hooks'].values():
                for group in groups:
                    for handler in group.get('hooks', []):
                        if handler.get('type') == 'command':
                            handler['command'] = managed_command(handler['command'])
            save(STATE / 'claude-settings.json', json.dumps(managed, indent=2) + '\n')


def main():
    if not (ROOT / '.git').is_dir():
        raise SystemExit('Install from the main checkout of the project (the one with the .git folder), after review.')
    install_codex()
    install_claude()
    print(f'Backups: {BACKUP}\nCodex: review and trust these hooks in /hooks; do not bypass hook trust.')


if __name__ == '__main__':
    main()
