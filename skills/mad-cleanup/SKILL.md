---
name: mad-cleanup
description: Preview or run the project's conservative Git worktree cleanup from chat. Removes only worktrees that are finished, merged, clean, quiet and unused, and reports every kept one with its reason. Use when the owner asks to clean up worktrees or to see what takes space.
---

Run the existing tool from the project's main checkout; do not replace this request with terminal instructions for
the owner. The procedure is `docs/workflow/STORAGE_CLEANUP.md`.

- `/mad-cleanup` or `/mad-cleanup preview`: `python3 tools/storage_cleanup.py`.
- `/mad-cleanup clean` or `/mad-cleanup --clean`: `python3 tools/storage_cleanup.py --clean`.

No mode means preview. A `clean` invocation, or an explicit request to remove the eligible worktrees, authorizes that
one guarded run; do not ask for the same permission again. A question about cleanup is not an instruction to delete.
Pass no other arguments or paths. For an unknown mode, explain the two modes and delete nothing.

Run as the normal user who owns the repository. Keep the tool's checks and receipts intact: no sudo, no forced
removal, no bypass of a skip, and never delete a proposal folder. If the run fails, report the actual error and any
receipt already written; do not retry by weakening a check.

Read the JSON report the tool names. Report the eligible count for a preview or the removed count for a clean run,
the main reasons worktrees were kept, and the proposal folders with their sizes, clearly marked as needing a separate
look. Link the report and the restoration receipts. Zero eligible means nothing was removed. Never present a
proposal as deleted or promise recovered space.
