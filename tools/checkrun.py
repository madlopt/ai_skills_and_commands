#!/usr/bin/env python3
"""Execute an explicitly owner-selected, content-bound verification proposal.

This is an auditable workflow guard, not authentication or a shell sandbox. The agent must
record a real owner answer ("the owner" is the person the sessions work for). Direct commands
outside this runner still obey the project's own rules; the procedure is docs/workflow/VERIFY.md.
"""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import argparse
import fcntl
import glob
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import time
import tempfile


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    os.replace(temporary, path)


def required(value, keys):
    for key in keys:
        if not value.get(key):
            raise ValueError('Missing required field: ' + key)


def snapshot(root, patterns):
    """Hash declared relevant inputs, including directory membership and missing paths."""
    if not patterns:
        raise ValueError('Declare relevant input files/directories/globs, including dependencies and fixtures')
    result = {}
    for pattern in patterns:
        if Path(pattern).is_absolute() or '..' in Path(pattern).parts:
            raise ValueError('Inputs must be repository-relative: ' + pattern)
        paths = glob.glob(str(root / pattern), recursive=True)
        if not paths:
            result['missing:' + pattern] = None
        for name in paths:
            p = Path(name)
            entries = [p] + (sorted(p.rglob('*')) if p.is_dir() else [])
            for entry in entries:
                if not entry.resolve().is_relative_to(root):
                    raise ValueError('Input escapes repository: ' + str(entry))
                key = str(entry.relative_to(root))
                if entry.is_file():
                    result[key] = {'sha256': hashlib.sha256(entry.read_bytes()).hexdigest(),
                                   'mode': entry.stat().st_mode & 0o7777,
                                   'link': os.readlink(entry) if entry.is_symlink() else None}
                elif entry.is_dir():
                    result[key + '/'] = 'directory'
    return result


def validate(plan):
    if plan.get('version') != 1:
        raise ValueError('Expected proposal version 1')
    required(plan, ('task', 'requirement', 'acceptance', 'root', 'options', 'recommended'))
    ids = [o['id'] for o in plan['options']]
    if len(set(ids)) != len(ids) or plan['recommended'] not in ids:
        raise ValueError('Option IDs must be unique; recommendation must name an option')
    none = [o for o in plan['options'] if o['id'] == 'none']
    if len(none) != 1 or none[0].get('steps') != []:
        raise ValueError('Include option none with an empty steps list')
    for option in plan['options']:
        required(option, ('id', 'title', 'coverage', 'omissions', 'estimate', 'setup_estimate'))
        required(option['estimate'], ('basis',))
        bounds = option['estimate'].get('seconds')
        if bounds is not None and (not isinstance(bounds, list) or len(bounds) != 2 or
                                   any(type(n) not in (int, float) for n in bounds) or not 0 <= bounds[0] <= bounds[1]):
            raise ValueError('Estimate seconds must be [low, high] or null (unknown)')
        if option['id'] == 'none' and bounds != [0, 0]:
            raise ValueError('No tests has zero test execution time')
        if option['id'] != 'none' and not option.get('steps'):
            raise ValueError('Use the explicit none option for no execution')
        step_ids = set()
        for step in option['steps']:
            required(step, ('id', 'argv', 'purpose', 'inputs', 'environment', 'timeout_s'))
            if step['id'] in step_ids or not step['id'].replace('-', '').replace('_', '').isalnum():
                raise ValueError('Step IDs must be unique safe filenames')
            step_ids.add(step['id'])
            if not isinstance(step['argv'], list) or not all(isinstance(a, str) for a in step['argv']):
                raise ValueError('argv must be a nonempty string array')
            if type(step['timeout_s']) not in (int, float) or step['timeout_s'] <= 0:
                raise ValueError('Positive per-step timeout required')
            if step['timeout_s'] > 600:
                required(step, ('why_shorter_insufficient',))
            if not isinstance(step.get('env', {}), dict):
                raise ValueError('env must be a dictionary')
            root = Path(plan['root']).resolve()
            if not (root / step.get('cwd', '.')).resolve().is_relative_to(root):
                raise ValueError('Step cwd escapes repository')


def environment_snapshot(step):
    env = dict(os.environ, **step.get('env', {}))
    keys = set(step.get('env_keys', [])) | set(step.get('env', {})) | {
        'PATH', 'GOFLAGS', 'GOOS', 'GOARCH', 'CGO_ENABLED', 'DISPLAY', 'GOTOOLCHAIN',
        'GOWORK', 'PYTHONPATH', 'NODE_ENV', 'VIRTUAL_ENV'}       # a step's env_keys adds project-specific ones
    executable = shutil.which(step['argv'][0], path=env.get('PATH'))
    return {'values': {k: digest(env.get(k)) for k in sorted(keys)},
            'executable': executable,
            'binary': hashlib.sha256(Path(executable).read_bytes()).hexdigest() if executable else None}


def fingerprint(step):
    # Purpose/estimate prose does not invalidate actual execution evidence.
    return digest({k: step.get(k) for k in ('argv', 'cwd', 'env', 'environment', 'snapshot', 'environment_snapshot')})


def seal(plan):
    validate(plan)
    root = Path(plan['root']).resolve()
    plan['root'] = str(root)
    for option in plan['options']:
        for step in option['steps']:
            # Bind visible command definitions as well as the declared dependency set.
            inputs = set(step['inputs'])
            cwd = root / step.get('cwd', '.')
            for arg in step['argv']:
                candidate = (cwd / arg).resolve()
                if candidate.is_relative_to(root) and candidate.is_file():
                    inputs.add(str(candidate.relative_to(root)))
            if Path(step['argv'][0]).name in ('make', 'gmake'):
                inputs.add(str((cwd / 'Makefile').relative_to(root)))
            if (root / 'tools/checkrun.py').is_file():
                inputs.add('tools/checkrun.py')
            step['inputs'] = sorted(inputs)
            step['snapshot'] = snapshot(root, step['inputs'])
            step['environment_snapshot'] = environment_snapshot(step)
    return plan


def check_inputs(plan, option):
    for step in option['steps']:
        if ('snapshot' not in step or step['snapshot'] != snapshot(Path(plan['root']), step['inputs'])
                or step.get('environment_snapshot') != environment_snapshot(step)):
            raise ValueError('Relevant inputs/environment changed or unsealed for ' + step['id'] + '; review affected checks before a new proposal')


def show(plan):
    validate(plan)
    print('Task: ' + str(plan['task']) + '\nRequirement: ' + plan['requirement'])
    print('Stop when: ' + plan['acceptance'])
    for option in plan['options']:
        estimate = option['estimate']
        print('\n' + option['id'] + ': ' + option['title'] + (' [recommended]' if option['id'] == plan['recommended'] else ''))
        print('Test seconds: ' + str(estimate.get('seconds', 'unknown')) + '; basis: ' + estimate['basis'])
        print('Setup/build: ' + option['setup_estimate'])
        print('Covers: ' + option['coverage'] + '\nUnverified: ' + option['omissions'])
        for step in option['steps']:
            print('  ' + step['id'] + ': ' + json.dumps(step['argv']) + ' — ' + step['purpose'])
    print('\nAsk the owner which option is right. No selection is inferred from silence.')


def approve(plan, option_id, answer, source, receipt):
    validate(plan)
    if not answer.strip() or not source.strip():
        raise ValueError('Real verbatim owner answer and source required; agent recommendation is not approval')
    option = next((o for o in plan['options'] if o['id'] == option_id), None)
    if option is None:
        raise ValueError('Unknown option')
    check_inputs(plan, option)
    value = dict(version=1, plan=plan, plan_hash=digest(plan), option=option_id,
                 owner_answer=answer, answer_source=source, approved_at=time.time(), results={})
    # A separate receipt for a new answer; never erase completed/failed history.
    with Path(receipt).open('x') as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
    return value


def execute(step, root, log):
    """No shell interpolation; stop the whole process group on timeout or interruption."""
    with open(log, 'wb') as stream:
        process = subprocess.Popen(step['argv'], cwd=root / step.get('cwd', '.'),
                                   env=dict(os.environ, **step.get('env', {})),
                                   stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=step['timeout_s'])
            return 'passed' if code == 0 else 'failed', code
        except BaseException as error:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            # The parent can exit on TERM while descendants ignore it. Kill the remaining group too.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            if isinstance(error, subprocess.TimeoutExpired):
                return 'timeout', None
            raise


def run(receipt, executor=execute):
    path = Path(receipt).resolve()
    with path.with_name(path.name + '.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = read(path)
        plan = record['plan']
        validate(plan)
        if digest(plan) != record['plan_hash'] or not record['owner_answer'].strip() or not record['answer_source'].strip():
            raise ValueError('Invalid approval record')
        option = next(o for o in plan['options'] if o['id'] == record['option'])
        check_inputs(plan, option)
        if option['id'] == 'none':
            record['status'] = 'waived; not tested'
            save(path, record)
            print(record['status'])
            return 0
        for step in option['steps']:
            prior = record['results'].get(step['id'])
            if prior:
                if prior['status'] == 'passed' and prior['fingerprint'] == fingerprint(step):
                    print(step['id'] + ': existing pass reused; no rerun')
                    continue
                raise ValueError(step['id'] + ': previous attempt not passed; new owner selection required before retry')
            if step.get('reuse'):
                evidence = read(step['reuse']['receipt'])['results'][step['reuse']['step']]
                if (evidence['status'] != 'passed' or evidence['fingerprint'] != fingerprint(step)
                        or not Path(evidence['log']).is_file()):
                    raise ValueError('Reuse evidence does not apply to ' + step['id'])
                record['results'][step['id']] = dict(evidence, reused_from=step['reuse'])
                save(path, record)
                continue
            check_inputs(plan, option)
            log = str(path.with_name(path.name + '.' + step['id'] + '.log'))
            result = dict(status='running', fingerprint=fingerprint(step), log=log, started=time.time())
            record['results'][step['id']] = result
            save(path, record)  # a crash leaves an attempt, never permission to retry silently
            status, code = executor(step, Path(plan['root']), log)
            if status == 'passed':
                try:
                    check_inputs(plan, option)
                except ValueError:
                    status = 'inputs changed during execution; result not reusable'
            result.update(status=status, exit_code=code, seconds=time.time() - result['started'])
            save(path, record)
            print(step['id'] + ': ' + status)
            if status != 'passed':
                print('Stopped; later steps unrun. Diagnose before proposing any retry.')
                return 1
        record['status'] = 'selected checks passed; omissions remain as recorded'
        save(path, record)
        return 0


def fast_checks(names):
    """Run a single owner-configured batch in the current Git worktree."""
    def git_path(*args):
        value = subprocess.check_output(['git', 'rev-parse', '--path-format=absolute', *args], text=True)
        return Path(value.strip())

    root = git_path('--show-toplevel')
    state = git_path('--git-common-dir').parent / '.mad'
    config = read(state / 'fast-checks.json')
    if not isinstance(config, dict):
        raise ValueError('Expected an object in fast-checks.json')
    budget = config['budget_seconds']
    if type(budget) is not int or budget <= 0:
        raise ValueError('budget_seconds must be a positive integer')
    commands = config['checks']
    if not isinstance(commands, dict) or len(names) != len(set(names)):
        raise ValueError('Expected named checks without duplicates')
    for name in names:
        argv = commands.get(name)
        if not isinstance(argv, list) or not argv or not all(isinstance(v, str) and v for v in argv):
            raise ValueError(f'No valid preauthorized command for {name!r}')
    folder = Path(tempfile.mkdtemp(prefix='fast-run-', dir=state))
    print('Fast-check results:', folder, flush=True)
    record = {'root': str(root), 'budget_seconds': budget, 'checks': names, 'results': []}
    receipt = folder / 'receipt.json'
    save(receipt, record)
    deadline = time.monotonic() + budget
    for i, name in enumerate(names):
        remaining = deadline - time.monotonic()
        result = {'name': name, 'argv': commands[name], 'status': 'running', 'log': f'{i}.log'}
        record['results'].append(result)
        save(receipt, record)
        try:
            if remaining <= 0:
                status, code = 'timeout', None
            else:
                status, code = execute({'argv': commands[name], 'timeout_s': remaining}, root, folder / result['log'])
        except OSError as exc:
            status, code = 'failed', None
            result['error'] = str(exc)
        result.update(status=status, exit_code=code)
        save(receipt, record)
        print(name, status)
        if status != 'passed':
            return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('seal', 'show'):
        q = sub.add_parser(name); q.add_argument('proposal')
    q = sub.add_parser('approve'); q.add_argument('proposal'); q.add_argument('--option', required=True)
    q.add_argument('--answer', required=True); q.add_argument('--source', required=True); q.add_argument('--receipt', required=True)
    q = sub.add_parser('run'); q.add_argument('receipt')
    q = sub.add_parser('fast', help='run owner-preauthorized checks with one shared timeout')
    q.add_argument('names', nargs='+')
    args = parser.parse_args()
    try:
        if args.action == 'fast':
            return fast_checks(args.names)
        if args.action == 'seal':
            save(args.proposal, seal(read(args.proposal)))
        elif args.action == 'show':
            show(read(args.proposal))
        elif args.action == 'approve':
            approve(read(args.proposal), args.option, args.answer, args.source, args.receipt)
        else:
            return run(args.receipt)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(2, 'checkrun: ' + str(error) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
