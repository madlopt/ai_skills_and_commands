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
4. For implementation, bind the task with the engine of the current chat:
   `python3 tools/continuity/session.py bind N --engine ENGINE --worktree PATH --scope "authorized objective"`.
   Replace ENGINE with `claude`, `codex` or `antigravity`. The host supplies the session ID as described in
   `docs/workflow/CONTINUITY.md`. An activated successor is already bound. General questions need no binding.
5. Continue the recorded next action. At CONTEXT CHECKPOINT, save CURRENT and keep working. At CONTEXT HANDOFF,
   save CURRENT, commit your own changes and mark the session ready with outcome `rotate` and its next action.
   In an automatic Claude chain, ending the turn triggers the background successor. In an automatic Codex chain,
   follow `mad-next` through creation and confirmation before ending the source turn. For manual continuation,
   including Antigravity without a project hook adapter, give the saved resume instruction.
6. Write the closing line `close me; next: /mad-resume <number>` only when this session really ends and no
   successor starts by itself. Never write it while the session continues or waits for an answer.
