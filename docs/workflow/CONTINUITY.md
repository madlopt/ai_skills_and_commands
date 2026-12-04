# Context continuity

A long task outlives one chat. When a chat's context fills up, the program compacts it: it replaces the conversation
with its own summary, and decisions, failed attempts and exact words are lost. Continuity avoids that. It measures
how full each chat really is, tells the session to save its state in time, and hands the task to a fresh chat that
starts from the saved record ([SESSION.md](SESSION.md)) instead of from a summary.

The scripts are in `tools/continuity/`. Runtime files live in `<project>/.mad/continuity/`; the task record stays the
authority. "The owner" is the person the sessions work for.

## Install

```sh
python3 tools/continuity/install.py
```

It adds one command hook per lifecycle event to Claude Code (`.claude/settings.json` of the project) and to Codex
(`~/.codex/hooks.json`), and a status line for Claude when the project has none. Every file it changes is backed up
first. In Codex, review and trust the hooks in `/hooks`. Antigravity needs its own hook adapter, which is not part of
this package; the scripts already understand `--engine antigravity`.

## Normal task work

1. Read the rules once, run `python3 tools/continuity/session.py packet N`, verify the worktree, branch and HEAD.
2. Register implementation work:
   `python3 tools/continuity/session.py bind N --engine claude|codex|antigravity --session SESSION_ID --worktree /actual/worktree --scope "the objective the owner authorized"`.
   Inside the chat `--session` can be left out: Claude names its chat to its commands in `CLAUDE_CODE_SESSION_ID`
   (the session-start hook prints the same ID as "Mad continuity session ID"), Codex in `CODEX_THREAD_ID`,
   Antigravity in `ANTIGRAVITY_CONVERSATION_ID`. `bind` prints the ID it used. `--manual` keeps this session out of
   automatic handoff. Binding takes a lease on the worktree: two sessions never own one worktree at the same time.
3. Work. The hook measures the context after tool calls. `CONTEXT CHECKPOINT` means: refresh CURRENT in the task
   record and keep working. It is not a request to stop.
4. `CONTEXT HANDOFF` means: finish a small safe step, update CURRENT, commit only your own work, then
   `python3 tools/continuity/session.py ready --session SESSION_ID --outcome rotate --next-action "the exact next step"`
   and end the turn. `--outcome done` and `--outcome blocked` end the chain instead of continuing it.
5. What happens next depends on the program and on `tools/continuity/policy.json`:
   - **Claude** (`claude_auto_handoff`): ending the turn after `ready --outcome rotate` starts one background Claude
     session with Remote Control on the same task. `ready` prints its name. `session.py claude-auto off --session ID`
     opts one session out.
   - **Codex** (`codex_auto_handoff`): the session follows `mad-next`: `next_session.py prepare`, `begin`, the Codex
     app's own tool creates the chat, `confirm`; the new chat runs `activate`. The script never creates a chat or
     starts a model itself.
   - **Manual**: the session ends with the resume line (`/mad-resume N`) and the owner opens the next chat.

A successor is already registered: it does not bind again. It continues the same authorized scope only; it never
answers a question that was waiting for the owner, and it never revives a session the owner stopped.

## Measurement

The current request's context, including cached input, counts toward capacity; cumulative usage across requests
does not. Claude reports its window through the status line; Codex through its session log. The thresholds are
computed from what is measured, not from hard-coded model limits: checkpoints begin well before the limit and the
handoff leaves a reserve large enough to finish saving. When the telemetry is unknown the hook warns once.

Automatic compaction is blocked by the PreCompact hook. In Codex the owner's explicit manual `/compact` is allowed
as an emergency rescue when `codex_manual_compaction` is true.

## Limits of an automatic chain

A chain continues for at most twelve hours from its start (`MAX_CHAIN_HOURS` in `session.py`). It stops on
cancellation, a failed or interrupted turn, a required approval, a changed Git state or record between handoff and
activation, or a handoff that changed nothing. `python3 tools/continuity/session.py cancel --session ID` cancels
future launches; interrupt a running session in its own program.

## Saving after a stop

A finished, blocked or cancelled state controls automatic continuation only. It never blocks tools and never
overrides a later direct instruction from the owner to save something. Saving does not restart the chain.

## Research without a numbered task

A research chat that belongs to no task saves its state to the record the hook names
(`.mad/continuity/research/SESSION_ID/CURRENT.md`, with `## Objective`, `## Decisions`, `## Unfinished`,
`## Sources`) and hands off with `next_session.py prepare-research`. It never takes a worktree lease.
`session.py finish-research` ends it; `session.py reopen-research` resumes it on a new direct request.

## What it does not do

Continuity does not remove plan limits and does not guarantee recall: a decision that was never written into the
task record is lost with the chat that made it. It approves nothing: a test plan, a merge or a product choice that
waited for the owner still waits.
