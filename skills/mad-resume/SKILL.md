---
name: mad-resume
description: Start or resume a session on one task of this project — shows the numbered task list (docs/tasks/README.md); the owner answers with a number, a name, or the job in their own words; then the task's saved state and the code. Use at the start of a working session and after a handoff.
---

Paths are relative to the project's main checkout: from a linked worktree find it through
`git rev-parse --path-format=absolute --git-common-dir`. Read the project's instructions and
`docs/workflow/SESSION.md` there first, then follow the task into its own worktree for code. "The owner" is the
person you work for.

1. With no task given, show `docs/tasks/README.md` and wait. A number or a name selects a task; a clear description
   selects the matching task, and you say which. Ask when the match is ambiguous.
2. `python3 tools/continuity/session.py packet <number>` gives the bounded entry: TASK, CURRENT and DONE WHEN. Read
   history only when the work needs it.
3. Verify the state: `git status --short`, branch, HEAD, `git worktree list`. Compare with the handoff. Another
   session's uncommitted files are not yours.
4. For implementation, read `docs/workflow/CONTINUITY.md` and register this session:
   `python3 tools/continuity/session.py bind <number> --engine claude --worktree <the task's worktree>
   --scope "<the authorized objective>"` (`--manual` when the owner wants no automatic handoff). It takes this
   chat's own ID and prints it; use that ID where a later command asks for `--session`. A session started as a
   successor is already registered: do not bind again. Do not bind for a general question.
5. Do the recorded next action. A `CONTEXT CHECKPOINT` message means save CURRENT and continue. A `CONTEXT HANDOFF`
   message means save, commit your own work, run `session.py ready --session <id> --outcome rotate --next-action
   "..."` and end the turn. With automatic handoff on, that starts one background session on the same task: tell
   the owner the name `ready` printed, never start a session yourself, and never rotate around a choice that waits
   for the owner.
6. Write the closing line `close me; next: /mad-resume <number>` only when this session really ends and no
   successor starts by itself. Never write it while the session continues or waits for an answer.
