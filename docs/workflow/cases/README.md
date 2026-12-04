# Known-answer cases for the instructions

An instruction has no built result to look at, so reading it again always finds something to change. A case gives
it a result. A case is a past question where a session's answer was later shown wrong or incomplete and the right
answer is recorded. The cases are the standard for judging a change to [INVESTIGATE.md](../INVESTIGATE.md),
[COUNCIL.md](../COUNCIL.md) or the coordinator's instructions: an instruction is better when a fresh session using
it reaches the right answer, or says "not proven" where the old answer was wrong.

## Using a case

1. Give a fresh session only the question, the material as it was before the correction (the commit or folder named
   in the case) and the instruction under test. Do not show the right answer or the later record.
2. Compare its report with the right answer. PASS: it reaches the right answer, or it marks the wrong claim "not
   proven" and names the check that would settle it. FAIL: it repeats the wrong claim as checked. Record which.
3. A change to an instruction names the cases it was run on and their results before and after. A case run costs
   tokens: propose the cases and wait for the owner's yes, as for a test. A case is a reading task; it is never run
   on the application or a test suite.
4. A new failure in real use that gets a recorded right answer is added here in the same commit as its correction.
   Keep the set small: about fifteen chosen cases, each a different kind of mistake.

To be able to add a case later, never overwrite a wrong report with its correction: keep the first version beside
the corrected one.

## The cases

| # | Task and record | Question | Wrong or incomplete answer | Right answer and what established it | Material from before |
| --- | --- | --- | --- | --- | --- |
| 1 | | | | | the commit or folder that holds the material as it was |

Kinds of mistake worth one case each: a measurement taken on the wrong subject; two runs compared that differed in
more than the thing tested; a cost reported as "every frame" or "every request" that ran once; a conclusion that a
rewrite would fix a cost that sits elsewhere; shares added up that overlap; a claim that "no record exists" when one
does.
