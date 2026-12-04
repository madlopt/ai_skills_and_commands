#!/bin/sh
# install.sh /path/to/project — copy the mad- commands into a project.
# An existing file is never overwritten. Runtime files will live in <project>/.mad/, which is added to .gitignore.
# Plain POSIX sh: the same on Linux, macOS and the BSDs.
set -eu
src=$(cd "$(dirname "$0")" && pwd)
dst=${1:?usage: install.sh /path/to/project}
[ -d "$dst/.git" ] || { echo "$dst is not the main checkout of a Git repository"; exit 2; }

# copy_new FROM TO: every file under FROM that TO does not have yet. (cp -n is not portable: its exit code and its
# warnings differ between systems.)
copy_new() {
  (cd "$1" && find . -type f ! -name '*.pyc' ! -path '*/__pycache__/*') | while IFS= read -r f; do
    f=${f#./}
    if [ -e "$2/$f" ]; then
      echo "kept your own: $2/$f"
    else
      mkdir -p "$(dirname "$2/$f")"
      cp "$1/$f" "$2/$f"
    fi
  done
}

copy_new "$src/tools" "$dst/tools"
copy_new "$src/docs/workflow" "$dst/docs/workflow"
copy_new "$src/docs/tasks" "$dst/docs/tasks"
copy_new "$src/skills" "$dst/.claude/skills"
copy_new "$src/skills" "$dst/.agents/skills"
grep -qxF '.mad/' "$dst/.gitignore" 2>/dev/null || echo '.mad/' >> "$dst/.gitignore"
echo "Installed into $dst. Next: describe your tasks in docs/tasks/README.md; optional hooks: python3 tools/continuity/install.py"
