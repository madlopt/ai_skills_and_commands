#!/usr/bin/env python3
"""Conservative Git worktree cleanup. Default: report only; --clean removes eligible copies.

Only finished, clean, quiet worktrees whose work is saved are eligible; a worktree with an active continuity
lease (tools/continuity) is never touched. Extra folders to review are listed in tools/cleanup_proposals.json
(optional): [["relative/folder", "what to check before deleting"], ...]; they are only reported, never removed.
"""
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
import shlex
import subprocess
import sys
import time

QUIET_SECONDS = 24 * 3600
TERMINAL = {'done', 'cancelled', 'rotated', 'finished'}


def git(repo, *args):
    # Inspect the named checkout's real index and object store, never a caller's
    # alternate GIT_INDEX_FILE / GIT_DIR / command-line config environment.
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    r = subprocess.run(['git', '-C', str(repo), '-c', 'core.fsmonitor=false',
                        '-c', 'core.untrackedCache=false', *args], capture_output=True,
                       env={**env, 'GIT_OPTIONAL_LOCKS': '0'})
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors='replace').strip() or 'Git check failed')
    return r.stdout.decode(errors='surrogateescape')


def worktrees(repo):
    result, entry = {}, {}
    for field in git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0'):
        if not field:
            if entry:
                result[entry['worktree']] = entry
                entry = {}
        else:
            key, _, value = field.partition(' ')
            entry[key] = value
    return result


def inventory(path):
    """Physical allocation and newest mtime, without following links or counting inodes twice."""
    total, newest, seen = 0, path.lstat().st_mtime, set()
    for root, dirs, files in os.walk(path, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
        for name in dirs + files:
            p = Path(root, name)
            s = p.lstat()
            newest = max(newest, s.st_mtime)
            key = s.st_dev, s.st_ino
            if key not in seen:
                total += s.st_blocks * 512
                seen.add(key)
    return total, newest


# /tmp is a link to /private/tmp on macOS, and Git names the real folder.
TEMP_PLACES = {'/tmp', '/dev/shm', str(Path('/tmp').resolve())}


def under(value, parent):
    return value == str(parent) or value.startswith(str(parent) + '/')


def process_references_without_proc(path):
    """macOS and the BSDs have no /proc. `ps` gives the command lines and `lsof` the working folder, the program,
    the open files and the mapped files of this user's processes. Fail closed: when either gives no usable answer,
    the worktree is kept."""
    uid = str(os.getuid())
    wanted = {str(path), str(Path(path).resolve())}               # /tmp is a link to /private/tmp on macOS
    try:
        ps = subprocess.run(['ps', '-axww', '-o', 'pid=,uid=,args='], capture_output=True, text=True,
                            errors='replace', timeout=60, stdin=subprocess.DEVNULL)
        # lsof exits 1 when one file of many could not be read, so its exit code is not the test: its output is.
        files = subprocess.run(['lsof', '-w', '-u', uid, '-Fpn'], capture_output=True, text=True,
                               errors='replace', timeout=300, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f'cannot inspect processes: {type(error).__name__}'
    if ps.returncode or not ps.stdout.strip() or not any(line[:1] == 'p' for line in files.stdout.splitlines()):
        return 'cannot inspect processes: ps or lsof gave no answer'
    for line in ps.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[1] == uid and any(w in parts[2] for w in wanted):
            return f'used by process {parts[0]}'
    pid = None
    for line in files.stdout.splitlines():
        if line[:1] == 'p':
            pid = line[1:]
        elif line[:1] == 'n' and any(under(line[1:], w) for w in wanted):
            return f'used by process {pid}'
    return None


def process_references(path):
    """Fail closed on inaccessible processes belonging to this user; exited processes are harmless."""
    if not Path('/proc/self/stat').exists():
        return process_references_without_proc(path)
    inspection_error = None
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            cmd = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            refs = []
            for node in ['cwd', 'exe']:
                try:
                    refs.append(os.readlink(proc / node))
                except FileNotFoundError:
                    pass
            for fd in (proc / 'fd').iterdir():
                try:
                    refs.append(os.readlink(fd))
                except FileNotFoundError:
                    pass
            # Include mappings whose original file descriptors have already been closed.
            maps = (proc / 'maps').read_text()
            if str(path) in cmd or str(path) in maps or any(under(x, path) for x in refs):
                return f'used by process {proc.name}'
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            if proc.exists():
                # Keep looking so a known user gets reported ahead of an unknown one.
                # An inaccessible process must still veto removal if no use is found.
                inspection_error = inspection_error or f'cannot inspect user process {proc.name}'
    return inspection_error


class Cleaner:
    def __init__(self, main):
        self.main = Path(main).resolve()
        if os.getuid() != self.main.stat().st_uid or os.geteuid() != os.getuid():
            raise RuntimeError('Run cleanup as the repository owner, without sudo or another user')
        self.workspace = self.main.parent
        self.mad = Path(os.environ.get('MAD_STATE') or self.main / '.mad')
        self.state = Path(os.environ.get('MAD_CONTINUITY_STATE') or self.mad / 'continuity')
        self.output = self.mad / 'storage-cleanup'
        self.base = 'refs/heads/' + (os.environ.get('MAD_MAIN_BRANCH') or self.main_branch())
        self.tool_root = Path(__file__).resolve().parent.parent

    def main_branch(self):
        # The branch finished work is merged into: main when it exists, otherwise master (MAD_MAIN_BRANCH names another).
        try:
            git(self.main, 'show-ref', '--verify', '--quiet', 'refs/heads/main')
            return 'main'
        except RuntimeError:
            return 'master'

    def allowed(self, path):
        return ((path.parent == self.workspace and path.name.startswith('wt-'))
                or (str(path).startswith(str(self.mad) + '/'))
                or (path.parent == self.main / '.claude/worktrees')
                or (str(path.parent) in TEMP_PLACES and path.name.startswith(self.main.name + '-')))

    def protected(self, path):
        if not (self.state / 'leases').is_dir() or not (self.state / 'sessions').is_dir():
            return 'continuity records unavailable'
        key = hashlib.sha256(str(path).encode()).hexdigest()
        lease = self.state / 'leases' / (key + '.json')
        if lease.exists() and json.loads(lease.read_text()).get('status') not in TERMINAL:
            return 'active or blocked continuity lease'
        for source in (self.state / 'sessions').glob('*.json'):
            record = json.loads(source.read_text())
            if record.get('worktree') == str(path) and record.get('status') not in TERMINAL:
                return 'active or blocked session record'
        tasks = self.main / 'docs/tasks'
        if not tasks.is_dir():
            return 'task records unavailable'
        # Read only bounded current task summaries, never the historical archives.
        for task in tasks.glob('*.md'):
            with task.open() as stream:
                current = ''.join(line for _, line in zip(range(120), stream))
            if str(path) in current or path.name in current:
                return f'referenced by current task summary: {task.name}'
        return None

    def check(self, entry, now=None):
        path = Path(entry['worktree'])
        try:
            if path == self.main or path == self.tool_root or under(str(Path.cwd()), path):
                return 'main, tool, or current working checkout', 0
            if not self.allowed(path):
                return 'outside managed worktree locations', 0
            if not path.exists() or path.is_symlink() or path.resolve() != path:
                return 'absent or redirected path', 0
            current = worktrees(self.main).get(str(path))
            if not current or current.get('HEAD') != entry.get('HEAD') or current.get('branch') != entry.get('branch'):
                return 'worktree changed during scan', 0
            if 'locked' in current or 'prunable' in current:
                return 'locked or invalid worktree', 0
            if git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip() != str(self.main / '.git'):
                return 'different repository', 0
            git(self.main, 'merge-base', '--is-ancestor', entry['HEAD'], self.base)
            admin = Path(git(path, 'rev-parse', '--absolute-git-dir').strip())
            if any(admin.rglob('*.lock')):
                return 'private Git lock state', 0
            if any((admin / marker).exists() for marker in (
                    'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_LOG', 'MERGE_HEAD',
                    'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'AUTO_MERGE', 'config.worktree')):
                return 'private Git operation/configuration state', 0
            if git(path, 'for-each-ref', '--format=%(refname)', 'refs/worktree', 'refs/bisect', 'refs/rewritten').strip():
                return 'private worktree references', 0
            # Removing a worktree also removes its private HEAD reflog. Preserve recoverable work.
            for commit in set(git(path, 'reflog', 'show', '--format=%H', 'HEAD').splitlines()):
                git(self.main, 'merge-base', '--is-ancestor', commit, self.base)
            if (admin / 'ORIG_HEAD').exists():
                original = git(path, 'rev-parse', '--verify', 'ORIG_HEAD^{commit}').strip()
                git(self.main, 'merge-base', '--is-ancestor', original, self.base)
            if git(path, 'status', '--porcelain', '--untracked-files=all').strip():
                return 'modified or untracked files', 0
            if git(path, 'ls-files', '--others', '--ignored', '--exclude-standard').strip():
                return 'ignored files need separate review', 0
            # Sparse/assume-unchanged entries can hide edits from git status.
            if any(line and line[0] != 'H' for line in git(path, 'ls-files', '-v').splitlines()):
                return 'special index flags or unmerged entries', 0
            staged = git(path, 'ls-files', '--stage')
            if any(line.startswith('160000 ') for line in staged.splitlines()):
                return 'submodule checkout needs separate review', 0
            reason = self.protected(path)
            if reason:
                return reason, 0
            size, newest = inventory(path)
            if (time.time() if now is None else now) - newest < QUIET_SECONDS:
                return 'files changed within the last 24 hours', size
            reason = process_references(path)
            if reason:
                return reason, size
            return None, size
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            return 'check failed: ' + str(exc), 0

    def proposals(self):
        """Named categories only: no assumption that age or size authorizes deletion."""
        items = []
        listed = Path(__file__).with_name('cleanup_proposals.json')
        for rel, description in (json.loads(listed.read_text()) if listed.is_file() else []):
            path = self.main / rel
            if path.is_dir() and not path.is_symlink():
                r = subprocess.run(['du', '-sxB1', '--', str(path)], capture_output=True, text=True)
                if r.returncode == 0:
                    items.append({'path': str(path), 'bytes': int(r.stdout.split()[0]), 'review': description})
        return sorted(items, key=lambda x: x['bytes'], reverse=True)

    def run(self, clean=False):
        self.output.mkdir(parents=True, exist_ok=True)
        with (self.output / 'run.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report = {'mode': 'clean' if clean else 'preview', 'eligible': [], 'removed': [], 'skipped': []}
            stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime()) + f'-{os.getpid()}'
            receipt = self.output / (stamp + '.jsonl')
            branches = set(git(self.main, 'for-each-ref', '--format=%(refname)', 'refs/heads').splitlines())
            with receipt.open('x') as stream:
                for entry in worktrees(self.main).values():
                    reason, size = self.check(entry)
                    item = {'path': entry['worktree'], 'head': entry['HEAD'], 'branch': entry.get('branch'), 'bytes': size}
                    if reason:
                        report['skipped'].append({**item, 'reason': reason})
                        continue
                    report['eligible'].append(item)
                    print(f"Eligible: {size/2**30:.2f} GiB  {item['path']}", flush=True)
                    if not clean:
                        continue
                    # Persist reconstruction instructions BEFORE deleting anything.
                    restore = ['git', '-C', str(self.main), 'worktree', 'add', '--detach', item['path'], item['head']]
                    # Always reconstruct the saved files, even if the preserved branch moves.
                    item['restore_argv'] = restore
                    item['restore_command'] = shlex.join(restore)
                    # Coordinate with continuity bind/ready; this lock does not authorize removal.
                    key = hashlib.sha256(item['path'].encode()).hexdigest()
                    with (self.state / 'leases' / (key + '.lock')).open('a') as lease_lock:
                        fcntl.flock(lease_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        reason, _ = self.check(entry)
                        if reason:
                            report['skipped'].append({**item, 'reason': 'recheck: ' + reason})
                            continue
                        stream.write(json.dumps({'status': 'planned', **item}) + '\n')
                        stream.flush()
                        os.fsync(stream.fileno())
                        try:
                            git(self.main, 'worktree', 'remove', item['path'])
                        except RuntimeError as exc:
                            report['skipped'].append({**item, 'reason': str(exc)})
                            continue
                        if Path(item['path']).exists() or item['path'] in worktrees(self.main):
                            raise RuntimeError('Removal verification failed: ' + item['path'])
                        git(self.main, 'cat-file', '-e', item['head'] + '^{commit}')
                        report['removed'].append(item)
                        stream.write(json.dumps({'status': 'removed', **item}) + '\n')
                        stream.flush()
                        os.fsync(stream.fileno())
            after = set(git(self.main, 'for-each-ref', '--format=%(refname)', 'refs/heads').splitlines())
            if not branches <= after:
                raise RuntimeError('A Git branch disappeared during the run')
            report['proposals'] = self.proposals()
            target = self.output / (stamp + '.json')
            target.write_text(json.dumps(report, indent=2) + '\n')
            rows = report['removed'] if clean else report['eligible']
            print(f"{'Removed' if clean else 'Eligible'}: {len(rows)} worktrees; "
                  f"{sum(r['bytes'] for r in rows if not r['path'].startswith('/dev/shm/'))/2**30:.2f} GiB disk, "
                  f"{sum(r['bytes'] for r in rows if r['path'].startswith('/dev/shm/'))/2**30:.2f} GiB RAM-backed storage.")
            print(f"Skipped: {len(report['skipped'])}. Full reasons: {target}")
            print('Extra proposals ONLY (sizes are whole folders, not guaranteed recoverable space):')
            for proposal in report['proposals']:
                print(f"  {proposal['bytes']/2**30:.2f} GiB  {proposal['path']} — {proposal['review']}")
            print(f'Restoration receipts: {receipt}')
            return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--clean', action='store_true', help='remove only eligible worktrees; otherwise preview')
    args = parser.parse_args()
    source = Path(__file__).resolve().parent.parent
    common = Path(git(source, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip())
    if common.name != '.git':
        raise RuntimeError('Expected a standard main repository (a .git folder)')
    Cleaner(common.parent).run(args.clean)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(f'Cleanup stopped: {exc}')
