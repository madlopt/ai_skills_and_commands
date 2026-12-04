"""Install and refresh public package files without taking ownership of local edits."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
TREES = [('tools', 'tools'), ('docs/workflow', 'docs/workflow'), ('docs/tasks', 'docs/tasks'),
         ('skills', '.agents/skills'), ('skills', '.claude/skills')]


def signature(data, mode):
    return hashlib.sha256(data).hexdigest() + ('+x' if mode & 0o111 else '')


def atomic_write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            tmp.chmod(mode)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def regular(root, path):
    for entry in (path, *path.parents):
        if entry == root:
            break
        if entry.is_symlink():
            return False
    return not path.exists() or path.is_file()


def install(root, preview, upgrade):
    manifest = root / '.mad/installed-files.json'
    ignore = root / '.gitignore'
    if not all(regular(root, path) for path in (manifest, ignore)):
        raise ValueError('Expected regular files for the install manifest and .gitignore')
    tracked = json.loads(manifest.read_text()) if manifest.exists() else {}
    legacy = json.loads((SOURCE / 'scripts/release-3031c18.json').read_text())
    for src, dst in TREES:
        for source in sorted((SOURCE / src).rglob('*')):
            if '__pycache__' in source.parts or source.suffix == '.pyc' or not source.is_file():
                continue
            relative = source.relative_to(SOURCE / src)
            key = str(Path(dst) / relative)
            path = root / key
            if not regular(root, path):
                print('KEEP (non-regular path)', key)
                continue
            data = source.read_bytes()
            mode = stat.S_IMODE(source.stat().st_mode)
            wanted = signature(data, mode)
            current = signature(path.read_bytes(), path.stat().st_mode) if path.exists() else None
            if current == wanted:
                tracked[key] = wanted
                continue
            baseline = tracked.get(key, legacy.get(str(source.relative_to(SOURCE))))
            if current is None:
                action = 'ADD'
            elif current == baseline:
                action = 'UPDATE'
            else:
                print('KEEP (local changes or unmanaged)', key)
                continue
            if action == 'UPDATE' and not (upgrade or preview):
                print('UPDATE AVAILABLE (use --upgrade)', key)
            else:
                print(action, key)
            if not preview and (action == 'ADD' or upgrade):
                # Keep the existing read/write permissions on files we refresh.
                if current is not None:
                    mode = (stat.S_IMODE(path.stat().st_mode) & 0o666) | (mode & 0o111)
                atomic_write(path, data, mode)
                tracked[key] = wanted
    if preview:
        return
    content = ignore.read_bytes() if ignore.exists() else b''
    if b'.mad/' not in content.splitlines():
        if content and not content.endswith(b'\n'):
            content += b'\n'
        atomic_write(ignore, content + b'.mad/\n', stat.S_IMODE(ignore.stat().st_mode) if ignore.exists() else 0o644)
    atomic_write(manifest, (json.dumps(tracked, indent=2, sort_keys=True) + '\n').encode(), 0o600)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--preview', action='store_true')
    group.add_argument('--upgrade', action='store_true')
    parser.add_argument('project', type=Path)
    args = parser.parse_args()
    root = args.project.resolve()
    if not (root / '.git').is_dir() or root == SOURCE:
        parser.error('Choose the main checkout of a separate Git project')
    lock = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        install(root, args.preview, args.upgrade)
    except (ValueError, OSError) as exc:
        parser.exit(1, f'install: {exc}\n')
    finally:
        os.close(lock)
