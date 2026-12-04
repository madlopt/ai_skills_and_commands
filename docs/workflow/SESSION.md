# Tasks, resume and handoff

This is the procedure behind `/mad-resume`. It keeps the state of the work in files instead of in a chat, so any
session — Claude, Codex, Antigravity, or a person — can pick a task up where the last one left it.

"The owner" is the person the sessions work for. "A session" or "a worker" is one chat of one program.

## The task list and the task record

`docs/tasks/README.md` is the numbered task list. Each task is one line that the scripts can read:

```text
12. `date-parser-weeks` — OPEN: accept ISO week dates in the date parser. See [CURRENT](date-parser-weeks.md).
```

The number, then the short name in backticks. The short name is also the file name: `docs/tasks/date-parser-weeks.md`.
[docs/tasks/TEMPLATE.md](../tasks/TEMPLATE.md) is an empty task record. Its parts, in this order:

- **TASK** — one line saying what the task is.
- **CURRENT** — a short block (aim under 80 lines), rewritten at every checkpoint. It is the only part a new session
  must read. It holds:
  - the contract: **requested result → approved constraints → intended change → acceptance check**;
  - branch, worktree and the recorded commit; what is landed and what is not;
  - the code entry points;
  - tests: the command, the tested commit, the result and the log; which tests the owner selected or waived;
  - unfinished work and the exact next action;
  - pending choices, each with the work that depends on it;
  - the current conclusion and its limits; rejected approaches and why;
  - files that belong to someone else and must not be touched.
- **OWNER WORDS** — every message of the owner that matters to the task, copied exactly, with its date and where it
  was said. A summary is never stored in place of the words.
- **WORK** — dated history, newest last. Long history moves to a linked file.
- **DONE WHEN** — one line: what the owner will see when the task is finished.

## Starting or resuming

1. With no task named, show the task list and wait. A number or a name selects a task; a clear description in the
   owner's own words selects the matching task, and the session says which. An ambiguous match is asked about. A new
   job the owner ordered gets the next number, a line in the list and a record with the owner's words.
2. Read the bounded entry: `python3 tools/continuity/session.py packet <number>` prints TASK, CURRENT and DONE WHEN
   and an index of the other headings. Read history only when the work needs it. An old question in the history is
   not an open question: check whether a later entry answers it.
3. Verify the state instead of trusting the note: `git status --short`, the branch, HEAD and `git worktree list`.
   If they differ from the handoff, inspect the commits. A job the record calls "running" is checked for real; a log
   that is absent or unfinished is not a pass. Another session's uncommitted files stay theirs, even after it stopped.
4. For implementation work, register the session ([CONTINUITY.md](CONTINUITY.md)), then do the recorded next action.
5. After an answer or an approval from the owner, record it and continue the work it unblocks in the same turn.

## Checkpoint and handoff

Checkpoint after a meaningful result, before a long job, and before stopping. A checkpoint is: rewrite CURRENT,
commit your own files (a `wip:` commit on a branch is a valid checkpoint), nothing else. Keep failed attempts and
their reasons when they would save the next session from repeating them. Never mark a running, timed-out or unrun
test as passed. Store evidence that must survive outside temporary folders and record its path.

Before a handoff, run `packet <number>` yourself and confirm that it shows what the next action needs. Put the
constraints that matter into CURRENT with links to the exact answers; do not rely on history the packet leaves out.

A switch between sessions is explicit: the old session stops and checkpoints, then the next one starts on the same
task and branch. Two sessions never own one worktree at the same time. The handoff message is one line: the task
number and name, the branch, the next action.

When several sessions share one checkout, commit only your own files and never reset, stash or clean the shared
tree. To save a note while someone else has edits there, commit it in a small separate worktree and bring only your
files back.

## Before asking the owner

"Ask when in doubt" means after reading the existing answers, not before.

1. Is it a fact? Then research it; do not ask the owner to invent a fact.
2. Search the task's OWNER WORDS and WORK, and the project's decision records, by meaning: the object's names,
   synonyms and older names. Read the matching entry and what was said around it.
3. Follow later corrections. A newer answer wins. Work that is still missing is work to do, not a reason to ask the
   same choice again.
4. If it is answered, use the answer and cite it in the record. If it is partly answered, keep the settled part and
   ask only what is missing.
5. A question to the owner names the exact thing asked about, says what the owner gets with each option, gives a
   recommendation, and can be answered with one word.

## Before ending an unfinished task

Before a final reply, compare the remaining work with the whole authorized scope. A pending choice holds only the
steps that depend on it or constrain it; do the other steps first. Do not invent busywork once they are done.

Ending is valid when the scope is complete, the owner paused the task, every remaining step depends on an unanswered
choice, a runtime failure occurred, or a handoff was reached. Say which, and what remains. An apology, an explanation
or a saved note is not a continuation: when the owner says "continue", the next step is work.

A status question about an unfinished task is answered briefly, and the work then goes on. A question that stands on
its own gets an answer and nothing more: it authorizes no new implementation.

## Steps and dependencies

For a task with several dependent steps, a compact table in CURRENT lets the next session tell a real prerequisite
from work that can go ahead:

| Step and deliverable | Depends on / why | State and blocker | Session / worktree | Completion evidence |
| --- | --- | --- | --- | --- |
| S1: concrete result | None, or the step or answer it needs | Ready, active, blocked or complete | who has it, and where | diff, file or approved check result |

A completed prerequisite unblocks a step that was already authorized; it approves no design, test or merge.
