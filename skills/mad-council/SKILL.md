---
name: mad-council
description: Hold a council — Claude, Codex and Gemini (Antigravity) answer one hard question about this project in bounded read-only rounds and end with one joint solution or a stated split. Mostly for investigations; also architecture and design trade-offs. Use when the owner asks for a council, or propose it when one program's reading is not enough.
---

Paths are relative to the project's main checkout (the folder that holds `tools/` and `docs/workflow/`). "The owner"
is the person you work for. Read `docs/workflow/COUNCIL.md` and follow it; the evidence standard is
`docs/workflow/INVESTIGATE.md`.

1. A council starts only after the owner's yes for this question. If the owner did not ask for it, propose it in one
   or two lines and wait; without a yes do the work yourself.
2. `python3 tools/council.py status --host claude` (in Codex: `--host codex`) — tell the owner in plain words which
   models answer now, and offer the setups and the effort (low, medium, high) as a numbered question at the end of
   the reply. Wait for the choice.
3. Write the question packet, then `start` (its flags, including the owner's words of approval, are in COUNCIL.md,
   "The rounds"), then your own round-1 answer before `round`. If `round` prints `STILL RUNNING`, or your command is
   cut off by its time limit, the round is still running: call `wait` until the result comes. Never hand the answer
   in twice and never start a second council. Cross-check, then the joint draft if a third round is due. This
   session is one of the voices.
4. A program that gives no answer is left out automatically and the council continues; never wait for it. Name it
   and the reason at the top of the report.
5. Report as COUNCIL.md, "The report". Nobody edits code or runs tests during a council.

This command adds no authority to implement the council's conclusion, start another task or run tests.
