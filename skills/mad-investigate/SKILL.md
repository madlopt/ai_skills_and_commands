---
name: mad-investigate
description: Investigate an uncertain cause, a fix that failed more than once, a consequential performance claim or an architecture recommendation using evidence that can be inspected. Use before naming a cause you have not proven, and whenever an earlier report on the same question turned out wrong.
---

Paths are relative to the project's main checkout. "The owner" is the person you work for. Read
`docs/workflow/INVESTIGATE.md` and follow it. Use the code and the measurements of the task's actual worktree.

1. Name the exact question, what a decision would change, and what evidence could reverse the recommendation. Read
   the task's current conclusion, its rejected approaches and its existing measurements before making new ones.
2. For an uncertain cause, fill the IS / IS NOT table before naming a cause. A cell holds an observation with its
   source or the words "not known".
3. List every cause that could produce the table and work to disprove each. Prefer the evidence that tells two
   causes apart over evidence that fits them all.
4. End in one of two ways only. **Proven:** the problem was switched on and off by changing the named cause and
   nothing else. **Not proven:** say so and name the one switch that would prove it.
5. Before sending the report, check yourself each claim that could change the owner's decision. Report in three
   parts: **Checked** (each claim with file and line, or the measurement), **Not proven** (each with the one check
   that would settle it), **Not looked at**. A repeat round first names the earlier claims it withdraws.
6. Keep observation, cause, remedy, verification and the owner's choice apart in the task record, with the limits of
   the evidence. Save a corrected report beside the original, never over it.

Running a test or a measurement still needs the owner's selection (`docs/workflow/VERIFY.md`). This command adds no
authority to implement a proposal or start another task.
