---
name: mad-verify
description: Verify a change with tests the owner chose. Proposes concrete test options with their time and what each leaves unverified, including "do not test", waits for the owner's choice, then runs exactly that option through tools/checkrun.py. A project may preauthorize named, time-limited checks. Use before running any test for a task, and when asked to verify a change.
---

Paths are relative to the project's main checkout; run the checks in the task's actual worktree. "The owner" is the
person you work for. Read `docs/workflow/VERIFY.md` and follow it.

1. Inspect the actual diff and the tested commit. Derive acceptance from the owner's request, not from the
   implementation.
2. Select the smallest sufficient set of checks: each one verifies the requested result or a specific behavior the
   change could break. Do not run anything to prepare the proposal, not even to time it; use existing logs for
   estimates and say "unknown" when there is none.
3. If every selected check is already named in the owner’s fast-check policy, run the complete set once with
   `python3 tools/checkrun.py fast NAME [NAME ...]` from the task worktree. Report the receipt and gaps.
   Otherwise use the selection procedure below. Write the proposal JSON (format: `tools/checkrun-example.json`) with the recommended option first, meaningful
   alternatives, and the option `none`. Then `python3 tools/checkrun.py seal PROPOSAL` and `show PROPOSAL`.
4. Present the menu in plain text at the end of your reply: for each option what it runs, how long, what it leaves
   unverified, and your recommendation. Wait. General approval of the task or of a merge is not approval of a test
   plan; silence selects nothing.
5. After the owner's real answer: `python3 tools/checkrun.py approve PROPOSAL --option ID --answer 'exact words'
   --source 'where it was said' --receipt RECEIPT`, then `python3 tools/checkrun.py run RECEIPT`.
6. Report requirement, technical behavior and surrounding requirements separately, each with its evidence and what
   stayed untested. A failure or timeout stops the batch: report it; a retry or a wider run is a new choice.

A choice of `none` is a valid waiver: report the behavior as untested and do not bring the waived tests back as a
condition for landing. Verification authorizes no unrelated fix and no merge.
