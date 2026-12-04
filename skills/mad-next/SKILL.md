---
name: mad-next
description: Codex only. Start one fresh Codex chat for a saved task, on the owner's direct request ("continue in another session") or when this chat reached its measured handoff limit in an automatic chain. Keeps the scope, the worktree and the model settings; an ordinary resume continues in the current chat.
---

Paths are relative to the project's main checkout. Read `docs/workflow/CONTINUITY.md`. The script
`tools/continuity/next_session.py` writes a durable receipt and checks the handoff and ownership; the Codex app's own
tools create the chat. Never use fork or resume to make fresh context.

1. Read the task's CURRENT and verify its actual worktree and branch. Find the source chat's ID from its continuity
   registration and the app's thread list, not from a title alone. If the source is this chat, finish its checkpoint
   and commit your own work first.
2. In the app, select this project on the source's host and a local environment. Do not create another Git
   worktree: the successor uses the saved one.
3. `python3 tools/continuity/next_session.py prepare N --source ID --worktree PATH --scope "same authorized
   objective" --next-action "precise saved step"`. Add `--owner-requested` only for the owner's direct request
   outside an automatic chain. This needs a clean task worktree and a committed task record. Read the receipt: its
   model and effort are the source's and are used unchanged.
4. `begin REQUEST` once. Pass its exact prompt and title to the app's `create_thread`, with the model and effort
   from the receipt. One `begin` permits one creation attempt.
5. Record the real thread ID at once: `confirm REQUEST --child ID --host HOST`. If creation timed out or the result
   is uncertain, look for the receipt's unique title in the app; never create another chat blindly.
6. The new chat first runs `activate REQUEST --session ITS_ID --wait 30`. It waits for the source's turn to finish,
   checks that Git, the record and the settings are unchanged, then takes the lease.
7. When launching from the source chat, give the new chat's name and end the turn right after `confirm`; waiting for
   activation there would deadlock. Report "created, waiting" apart from "active".

`cancel REQUEST` stops a pending activation. The script kills no session and approves nothing. If the app cannot
create the chat, give the saved resume line (`$mad-resume N`) for the owner to open by hand; never claim a chat was
created.
