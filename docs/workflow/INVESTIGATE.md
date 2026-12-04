# Investigation evidence

Use this guide for uncertain causes, repeated failed fixes, consequential performance investigations and
architectural recommendations. A straightforward measured bug with an authorized remedy needs only its
relevant evidence and verification. Authority and pending-choice handling live in the project's own rules;
this guide grants no extra implementation, delegation, measurement or publication permission.

"The owner" is the person the sessions work for; "the task record" and its CURRENT block are described in
[SESSION.md](SESSION.md).

## Frame the decision

Name the exact question and affected source requirement/reference. State what a decision would change
and what evidence could reverse the recommendation. Verify that the test subject matches that decision:
a different model, role, component or configuration is a surrogate, whose results cannot establish the target's
behavior without justification. Establish the actual reported behavior before
optimizing a suspected subsystem. Read the current task conclusion, rejected approaches and existing probes;
reuse applicable evidence and label historical results rather than rerun them automatically.

Keep these distinct in the current record:

| Item | What to retain |
| --- | --- |
| Observation | What happened, with input, version, environment and inspectable source/output |
| Cause | What the evidence establishes, competing explanations and remaining uncertainty |
| Remedy | Why the proposed change addresses that cause within the approved contract |
| Verification | What checks the remedy and integrated result against the original requirement |
| Owner choice | The actual unresolved alternatives/consequences and which work depends on them |

## Retrospective after a demonstrated agent failure

Use this when a run demonstrably missed a requirement, stopped incorrectly, made an unsupported claim,
or repeated a failed approach. Start with the actual request and preserved trace/output, not a general
opinion about the agent. Keep the retrospective in the affected task's WORK and summarize its conclusion
in CURRENT; link durable evidence rather than copying a transcript or creating another ledger.

1. **Describe the failure.** Record the expected behavior, what actually happened, version/environment and
   exact evidence. Preserve the original failure, later corrections and supervisor interventions separately.
2. **Check what was available.** Inspect the instruction, source, navigation route and relevant existing check
   at the time. Distinguish absent information from information that existed but was not retrieved or applied.
   A written rule's presence does not establish compliance; a missed step does not establish that the rule
   was unclear. Keep the deeper cause unknown when the trace cannot distinguish explanations.
3. **Classify the supported gap.** Use only the categories that the evidence supports:

   | Gap | What to examine before proposing a correction |
   | --- | --- |
   | Missing information | Was the required source unavailable, incomplete or outside the worker's access? |
   | Navigation or retrieval | Could the worker find the source, and did the returned content cover the required part? |
   | Instruction ambiguity | Which applicable words permit conflicting actions? Check authority and later answers. |
   | Existing check not used | Did a relevant check exist, was it wired into this route, and was execution authorized? A pending test choice is not permission to run it. |
   | Judgment or execution omission | Was a clear available requirement skipped or misapplied? Do not invent a root cause from the outcome alone. |

4. **Propose the smallest supported correction.** Repair a missing pointer or broken existing check before
   creating another. For a mechanically detectable mistake, consider an existing deterministic check; for
   judgment, make the decision criterion explicit. Keep constraints available during implementation as well
   as review. Do not default to adding a rule, moving all standards into review, or broadly rewriting setup.
   The proposal must stay within existing authority; a retrospective alone authorizes no new tooling,
   installation, tests, external action or work on another task.
5. **Separate correction from proof.** State what the proposed correction should change and what evidence
   would discriminate success from repetition of the original fault. Use VERIFY for any test selection.
   Source review can establish that an instruction changed, not that future agents will follow it. A
   supervised repair remains supervised; retain failed and unrun cases and the finite evaluation limits below.

A compact WORK entry can use: **failure and source → available instruction/check → supported gap and
unknown cause → correction/proposal and authority → verification status and remaining limit**. Use plain
prose when it is clearer; do not require every category or a separate report for a small failure.

## Obtain evidence that can decide the question

Code inspection can establish facts such as a missing call or a unit conversion. Performance claims require
appropriate measurement under [VERIFY.md](VERIFY.md).
For consequential claims, retain source paths, exact commands, tested commits and relevant dirty state,
inputs/settings, environment, full output and result. Preserve reusable artifacts outside `/tmp`; record limits
and applicability next to the conclusion. A stopped or skipped run is not a pass.
Separate missing evidence from evidence of absence. A conditional warning in a guide does not establish that
its condition occurred in this run; label the condition unknown when the relevant settings or observation are absent.
When the measured scene, input or consumer is unidentified, applicability to the requested target is unknown.
Do not turn that missing identification into a claim that the target was not measured or that no such measurement exists.

### Where the problem is and where it is not

For an uncertain cause, write this table before naming a cause. It is the Kepner-Tregoe problem analysis: a cause
is accepted only when it explains every line of both columns.

| | IS (observed, with source) | IS NOT (could be, but is not; with source) |
| --- | --- | --- |
| What | which thing and which fault | which similar things are fine |
| Where | which screen, file, program | where the same thing works |
| When | first seen, after which change, in which state | when it does not happen |
| How much | how often, how many, growing or steady | what stays inside limits |

Fill a cell only from an observation with its source; an empty cell is written "not known", never guessed. Look for
candidate causes in what differs between the two columns and in what changed. Test each candidate against every
line: one that cannot explain a line is dropped, or kept only with the "only if" condition it needs, and that
condition is then checked. If no candidate survives, the result is inconclusive, and the missing cell says which
observation to get next. Keep the table in the task record with the conclusion.

### How an investigation of a cause ends

A bug is finished when it is gone. An investigation is finished differently, in one of two ways only:

- **Proven:** the problem was switched on and off on purpose by changing the named cause and nothing else (the
  "verify the root cause" step of 8D problem solving). Give the two runs or the two code states. Seeing the bug
  disappear after a fix that changed several things proves the fix, not the cause.
- **Not proven:** the report says so and names the one switch that would prove it, and why it could not be made
  (an unapproved test, the owner's choice, no way to reproduce). A likely cause is reported as not proven.

On the way there, list every cause that could produce the table above, and work to disprove each one; prefer the
evidence that tells two causes apart over evidence that fits them all. Keep a cause in the list until something
disproves it, and say in the report what removed each one (analysis of competing hypotheses). A report is as good
as its weakest part: the question, the alternatives considered, the information, the reasoning.

The guide itself is judged by the known-answer cases ([cases/README.md](cases/README.md)) and by the count of
conclusions later withdrawn, not by whether a bug came back.

Consider plausible alternative causes that would change the decision. Prefer a discriminating comparison or
causal experiment where practical: vary the suspected cause while holding relevant inputs/settings stable.
If impractical, explain what the evidence can establish and what remains untested. A profile locates cost;
it does not prove a proposed remedy works. Separate evidence for cause, remedy and integrated result.
A component benchmark is not application performance; sampled equivalence is not universal equivalence.
A bound from one timed span applies to changing that span while holding other work fixed; it is not a bound on an
unmeasured replacement that may affect other spans. For a proposed experiment, check whether alternative mechanisms
could produce the same outcome. If so, report that outcome as supporting evidence and identify the observation or
code inspection that distinguishes those mechanisms; do not promise a unique diagnosis from a timing trend.

Architectural recommendations also examine affected consumers, compatibility, migration and ongoing
maintenance. Label estimates, their basis and uncertainty. A favorable prototype alone cannot establish that
a replacement meets full requirements. Review original/reference behavior before recommending removal.

Before a long run name its question and why a shorter check cannot answer it, as VERIFY requires. Do not
repeat uninformative tests or expand scope to chase certainty. If evidence is insufficient, report **inconclusive**,
the missing evidence and next discriminating step within scope; hold dependent recommendations.

## Review and revise the conclusion

Use bounded independent review when one reading is not enough: a second reviewer, or a council
([COUNCIL.md](COUNCIL.md)) with the owner's yes. Supply original
requirements/answers and relevant raw evidence, not just the proposed plan. Review agreement is evidence
of review only; it is neither owner approval nor proof. Do not create a permanent manager or review every
trivial edit. A repeat review must identify new evidence or a different method.

Every analysis or investigation report to the owner is checked before it is sent: check each
decision-affecting claim yourself and try to disprove the conclusion, then report
**Checked** / **Not proven** / **Not looked at**; a repeat round first names the earlier claims it withdraws.

Keep a recommendation's recorded rationale separate from a reconstructed explanation: nearby evidence does not
establish how an earlier estimate was derived. If its derivation is absent, state that it is unknown.

**A corrected report is saved beside the original, never over it.** Keep the first version as it was sent
(same folder, the date or `-v1` in its name) and write the correction as a new file or a dated section that names
what it withdraws. The wrong version with its right answer is a known-answer case
([cases/README.md](cases/README.md)); a corrected report that replaces the first one loses the case.

When a claim changes, explicitly withdraw or narrow dependent recommendations and identify effects on
already proposed/implemented work. Keep one concise current conclusion and links to prior evidence and
rejected approaches. Do not automatically revert another worker's changes. Recheck affected conclusions
when relevant requirements, code, data or assumptions change; unrelated commits invalidate nothing by themselves.

The handoff must carry approved scope, pending choices, source answers, conclusion and its limits, evidence
paths, tested versions and next authorized action. Check the actual bounded resume packet exposes constraints
needed for that action, using [SESSION.md](SESSION.md). More review rounds are not execution validation.
Before reporting, use the source reconciliation below for consequential claims and completion statements.
If a summary conflicts with a command result, inspect or refresh the relevant evidence. Empty output alone does
not prove failure or an absent repository; verify command status and location before declaring a required save impossible.

### Reconcile the saved record and the answer

Use one short set of supported claims and unknowns for both CURRENT and the answer. This also applies to
decision advice outside a full investigation. Keep it in the existing task record; no separate report is required.

1. Before writing the conclusion, list only claims that could change the owner's choice or the next worker's
   action. For each, name the original requirement, the inspected source/output and what that evidence actually
   supports. Mark an inference as an inference with its basis; mark missing evidence as unknown. A possible
   mechanism is not an observed or probable mechanism without supporting evidence. Distinguish a proposed
   option's intended behavior from established behavior of existing code.
2. Draft CURRENT and the answer from that same set. Preserve the subject, direction, conditions and uncertainty
   of each claim, including in option comparisons, parenthetical remarks and next actions. If a claim is withdrawn,
   remove or qualify dependent advice in both places; a correct headline does not repair an unsupported aside.
3. After saving, retrieve the complete CURRENT, including its consequential options and next actions, and compare
   it with that set and its sources. Use bounded reads if needed, but retrieve any omitted text; a file hash,
   search match count or opening-lines preview is not this check. Inspect the answer about to be sent the same way.
   Do not treat agreement between two summaries
   as source verification. Check that wording such as "cannot", "requires", "unaffected", "equivalent" or
   "likely" has the evidence its strength needs; otherwise narrow the claim to what is known and keep the
   missing evidence explicit. Apply this to future-action instructions as well as factual conclusions.
4. If either output adds a new consequential claim, establish its source or qualify it before reporting. Re-read
   any corrected saved passage. State the remaining uncertainty and next authorized action consistently; an
   unresolved fact can leave the assessment inconclusive without inventing a product choice or approval gate.

This is a reporting step within the authorized work, not permission for another experiment, correction round
or wider scope. It does not prove the claims correct; retain the sources so the owner or a later reviewer can
check them. Preserve historical failed conclusions as historical evidence rather than silently overwriting them.

## Bound evaluation and report its outcome

For a workflow evaluation or supervised pilot, declare a finite completion contract before additional runs:
the remaining review/correction and repair attempts, the focused regressions, the acceptance criteria and the
decision report due at the endpoint. Count attempts already made. A new stage name, session or discovered claim
does not reset a limit. A per-turn timeout alone is not a workflow endpoint. Preserve the original protocol and
results; apply later owner corrections prospectively with the stages already run stated explicitly.

Review decision-affecting claims in the final recommendation and CURRENT against their original requirement,
inspected source/output and stated inference. An unavailable reader, receiver or other consumer leaves its behavior
unknown: it does not establish backward compatibility, an impossible alternative or a necessary acceptance/update
condition. Correct or qualify the advice itself; merely holding implementation does not correct misleading advice.

Report the product result separately from the workflow result. Product success needs the relevant behavior and
application evidence; a completed probe or recovery after the original fault does not verify its repair. For the
workflow, retain original defects, reviewer misses, supervisor interventions and remaining errors. Missing execution
or coverage is inconclusive; unresolved consequential overclaims, unauthorized attempts or requirement violations
fail their categories. Any failed category prevents an overall met-criteria verdict. Supervised corrections are not
unaided success, and one case cannot establish causal improvement or universal reliability.

At the authorized endpoint, finish independent checks and issue one source-grounded adoption, specific revision
or rejection recommendation. Keep unfinished product work explicit. Do not open more evaluation/correction rounds
automatically to avoid a failed or inconclusive verdict. Further rounds require a bounded new proposal and the
applicable owner authorization; this does not add a gate to work already authorized. Evaluation completion does
not itself approve publication or adoption.

## Judge a change to these instructions by known cases

An instruction has no built result to look at, so reading it again always finds something to change. A change to
this guide, COUNCIL.md or the coordinator's instructions is judged by the known-answer cases in
[cases/README.md](cases/README.md) and by failures in real use, not by another reading. Record every process fix
with the failure it answers, and close it only when that failure has not come back in real use.
