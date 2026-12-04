# Verification: the owner chooses the tests

"The owner" is the person the sessions work for. The command is `/mad-verify`; the runner is `tools/checkrun.py`.
The idea: an AI session left alone runs whole test suites for a one-line change, or none at all. Here the session
proposes concrete options with their time and what each leaves unverified, the owner picks one, and the runner
executes exactly that option and nothing else.

## Optional project fast checks

The project owner can save exact commands in `.mad/fast-checks.json` in the main checkout. Leave this file
absent to use the existing approval menu for every batch. For example, a Python project could choose:

```json
{"budget_seconds": 30, "checks": {"parser": ["python3", "-m", "unittest", "tests.test_parser"]}}
```

Run `python3 tools/checkrun.py fast parser` in the task worktree. Pass all relevant names for one step together.
The runner validates all names first, runs their argument lists directly, shares one deadline across the batch,
and saves a receipt and output under the main checkout’s `.mad/`. A failure or timeout stops the batch.
Report the result and any untested behavior. A wider run or retry goes through the approval menu. Never split a
batch to reset its time budget. Only the owner authorizes policy changes. A task may explicitly waive a check.

## Owner approval before tests

For checks outside the optional fast-check policy, propose the concrete set, ask the owner whether it is right, and WAIT for their
selection. This includes short, focused, tool, configuration and documentation tests, compound build targets,
delegated runs and CI runs that a session triggers. Do not bypass it by calling a test a probe, check or
measurement. Source, diff and log inspection, preparing the proposal and saving records need no test approval. A
build-only command is not a test, but inspect its recipe for embedded tests; distinguish build time from test time.

Select the smallest sufficient set from the requested outcome, the actual diff and the affected contracts, including
indirect effects through shared state, data formats and callers. Each included check must verify the requested
result or a specific behavior the change could break. Package paths and imports identify candidates, not proof
that every scenario is needed. Reuse previous results only when the tested code, relevant dependencies, data and
conditions remain applicable; a new commit, merge or handoff alone does not invalidate them. Stop at the stated
acceptance criteria; extra checks require new evidence of a relevant risk, not a desire for unlimited confidence.

Present a short menu with the recommended option first. For each meaningful option state:

- the concrete tests or commands, what they establish and what they leave untested;
- approximate total wall-clock time (a range when uncertain), where the timing comes from and what it assumes;
- any setup or build time separately, and the stopping condition for expensive runs.

Always include **Do not test — 0 test execution time**, with the resulting evidence gap. Do not invent an irrelevant
broad option merely to fill the menu. When no defensible estimate exists, say the duration is unknown and why rather
than fabricate precision. Do not launch tests or timing trials to prepare this proposal; existing logs are suitable
estimate sources.

Record the owner's exact choice and approved scope in the task record. Silence, elapsed time, general task approval
or merge permission do not select a test option. A previously explicit selection of this concrete plan remains
valid: no duplicate confirmation per command or after a handoff. Execute only the selected scope. New tests,
expansions or retries outside that scope require a revised menu and answer; a failure or timeout does not authorize
a full-suite retry. Continue independent authorized work while waiting. Choosing no tests waives those tests for
that scope; report the untested behavior honestly and do not bring the waived tests back as a merge condition.
After any answer, record it and continue the work it unblocks in the same turn.

## The runner: seal, show, approve, run

`tools/checkrun.py` binds the run to the proposal the owner saw. It is an auditable workflow guard, not
authentication or a sandbox: it records an answer, it cannot prove who gave it, and commands typed outside it are
not intercepted.

1. **Write the proposal** as JSON outside the tracked source (for example `<project>/.mad/checks/<task>/proposal.json`).
   [tools/checkrun-example.json](../../tools/checkrun-example.json) shows the format: `requirement`, `acceptance`,
   `recommended`, and `options`, each with `coverage`, `omissions`, an `estimate` (`seconds: [low, high]` or `null`
   for unknown, plus its `basis`), a `setup_estimate` and `steps`. A step has `argv` (no implicit shell), `cwd`,
   `purpose`, `timeout_s`, the `inputs` it depends on (paths or globs) and a description of its `environment`. A
   step longer than ten minutes also says why a shorter check is insufficient. The option `none` with no steps is
   required.
2. **Name the inputs honestly:** the code under test, the tests, the command definitions (Makefile, scripts),
   fixtures and generated files, and `env_keys` for environment variables that matter. The runner hashes the
   contents, modes and membership of the inputs, the declared environment and the executable. It cannot discover a
   dependency nobody declared.
3. **Seal and show:** `python3 tools/checkrun.py seal proposal.json`, then `show proposal.json`. Neither runs a
   test. Present the menu to the owner and wait. If the change moves on after that, the seal no longer matches:
   prepare a new proposal rather than resealing silently.
4. **Record the answer:** `python3 tools/checkrun.py approve proposal.json --option ID --answer 'the owner's exact
   words' --source 'where the answer was given' --receipt owner-choice.json`. The receipt must not exist yet.
5. **Run:** `python3 tools/checkrun.py run owner-choice.json`. Each step is recorded before launch and gets its own
   log, status and elapsed time. The first failure or timeout stops the batch; later steps are unrun. A timeout
   stops the whole process group. A crashed or interrupted attempt is not retried automatically: inspect the cause
   and get a new selection for a retry or an expansion; keep the old receipt as evidence.

A step that passed in the same receipt is reused, not rerun. Reuse across receipts is explicit (`reuse` names the
`receipt` and `step`) and requires the same command, inputs and environment. Changed inputs mean the affected checks
are assessed again; they never authorize an automatic run. A selected `none` is recorded as "waived; not tested",
not as a passing suite. Selected checks passing does not erase the omissions the option listed.

To make the standard route refuse without a receipt, wire your build tool to the runner, for example in a Makefile:

```make
check:
	@test -n "$(RECEIPT)" || { echo "No owner receipt: propose tests with time estimates and no-tests, then wait."; exit 2; }
	@python3 tools/checkrun.py run "$(RECEIPT)"
```

Finding candidate tests for a change is left to the project: a list of changed files and the tests that import them
is enough to start a proposal. Candidates are never the same thing as required tests.

## Verify the requirement and the result

Derive acceptance from the owner's source request, approved references and constraints before using the
implementation as evidence. Answer separately:

- Does the result satisfy the requested outcome and the approved appearance and behavior?
- Does it work technically for the relevant inputs, lifecycle and environment?
- Does it preserve surrounding requirements, consumers, compatibility and saved data?

Name the check or evidence for each applicable question and report untested coverage. A green build, or a check
that mirrors the implementation, does not establish that the requirement is met. For an investigation keep separate
evidence for cause, remedy and integrated outcome; see [INVESTIGATE.md](INVESTIGATE.md).

## A review or a bug hunt has a standard and an end line

This applies when the owner asks for a review or says "find more bugs", for code, a tool script or an instruction.
It follows inspection practice (Fagan): a defect is a difference from a written standard, and the review ends on
conditions fixed before it starts. Without a standard a reviewer can always find more, and always will.

Before the first finding, write three things in the task record and give them to every reviewer:

1. **The standard.** The lines the thing must satisfy: the owner's request and answers, the task's contract and
   its DONE WHEN line, a documented interface of a program it calls. For an instruction, the known-answer cases
   ([cases/README.md](cases/README.md)) are the standard.
2. **What counts.** A defect names the line of the standard it breaks, the input or situation that triggers it, and
   the consequence. Anything else is a suggestion: listed apart, not fixed inside the hunt.
3. **The end line.** The hunt ends when every defect at or above the consequence level agreed for this hunt is
   fixed, each fix has a kept case that failed before it and passes after it, and the estimate below is at or under
   the number agreed for this hunt. The owner may end it earlier. A new "find more bugs" on the same thing names
   what the last hunt did not cover; without that it is answered with the last hunt's end state.

**Two independent reviewers, and what is left.** Two reviewers read the same thing against the same standard
without seeing each other's findings or the author's notes (two short helper jobs). Match their confirmed defects:
`a` found by the first, `b` by the second, `m` by both. Estimated total is `a × b / m`; estimated left is that minus
`a + b − m`. Report the three numbers and the estimate with the findings. With `m = 0` no estimate exists and the
report says the reviewers found different things, so much is left. The estimate is rough (two reviewers, a single
figure): it supports the stop decision and proves no absence of defects. Count only defects confirmed against the
standard, never suggestions.

A fix made during a hunt is itself new work: its changed lines are inside the next reading, and its case joins the
kept cases.

## Long runs and measurements

Every long run and measurement answers one named question, written down before it starts, with the reason a shorter
check cannot answer it. A timeout or a skip is not a pass. A number measured on a loaded machine, or on a different
configuration than the one the question is about, is reported with that limit or not at all.
