# Worktree cleanup

AI sessions make many Git worktrees and leave them behind. `/mad-cleanup` removes only the ones that are provably
finished, and lists everything else with the reason it was kept.

```text
/mad-cleanup          preview: what is eligible, what is skipped and why
/mad-cleanup clean    remove the eligible worktrees
```

Both run `tools/storage_cleanup.py` (preview) or `tools/storage_cleanup.py --clean` and report the result in chat.
A question about cleanup does not authorize deletion.

## What is eligible

Run as the normal user who owns the repository; the tool refuses another user or sudo. Stop work in a candidate
checkout before cleaning it. A worktree is removed only when all of this holds:

- it lives in a place the tool knows: `wt-*` beside the repository, under `<project>/.mad/`, under
  `.claude/worktrees/`, or `<repository-name>-*` in `/tmp` or `/dev/shm`;
- every commit in it is merged into the main branch; branches are kept;
- it has no tracked changes, no untracked or ignored files, and no private Git state;
- nothing in it changed in the last 24 hours;
- no task record and no continuity lease refers to it as active ([CONTINUITY.md](CONTINUITY.md));
- no running process uses it;
- every check succeeded. A failed check keeps the worktree.

The main checkout, the tool's own checkout and your current directory are always kept. Git removal is never forced.
The continuity records must exist (`<project>/.mad/continuity/`): without them the tool cannot tell an active
worktree from a finished one, so it removes nothing.

Process inspection is conservative: if a process of the same user cannot be inspected, the candidate is skipped.
On Linux it reads `/proc`; on macOS and the BSDs it asks `ps` and `lsof`, which takes a few seconds for each
candidate, and a candidate is skipped when they give no answer.
There is no override to treat unknown use as safe. The checks cannot stop an unrelated writer that starts after the
final check; this is not a guarantee against concurrent work.

## Proposals

`tools/cleanup_proposals.json` (optional) lists other folders worth a look, each with what to check first:

```json
[["build/old-previews", "old previews and binaries; keep the sources"]]
```

They are reported with their whole-folder sizes and are never deleted by either mode.

## Reports and restoration

Every run writes a timestamped JSON report under `<project>/.mad/storage-cleanup/`, including each skipped path and
its reason. A clean run writes a restoration receipt before each removal and records the removal after it. A
`planned` entry without `removed` is not proof that the removal succeeded.

Each receipt records the path, branch and commit, plus `restore_command`. Run that command to recreate the checkout
at the saved commit with a detached HEAD. It does not move the original branch, which may have advanced since.
