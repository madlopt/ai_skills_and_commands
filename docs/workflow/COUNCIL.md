# Council — Claude, Codex and Gemini discuss one question

A council is three programs — Claude, Codex and Gemini (through Antigravity, `agy`) — answering one hard question in
bounded rounds and ending with one joint solution or a clearly stated split. It is mostly for investigations, also
for architecture and design trade-offs. The ordinary one-program investigation stays
[INVESTIGATE.md](INVESTIGATE.md); the council adds a second and third reading, not a different standard of evidence.

"The owner" is the person the sessions work for. The script is `tools/council.py` (settings in
`tools/council.json`). The command is `/mad-council` in Claude and `$mad-council` in Codex. Runs are saved in
`<project>/.mad/council/<date-time>-<name>/`. Everything runs on the owner's subscription plans; no API key is used.

## The owner approves every council

A council spends the limits of three plans, so it never starts on a session's own judgment.

- The owner may ask for a council, in Claude or in Codex.
- A session may PROPOSE a council whenever it judges one is needed (typical cases: an uncertain cause, repeated failed
  fixes, a consequential architecture recommendation, two sessions' reports that contradict each other). It says in
  one or two lines why, shows the setups from `status`, and waits. Without a yes it does the work itself, as one
  program.
- A yes covers one council on one question with the setup and effort the owner chose. A third round after a
  two-round council, a higher effort, or a second council is a new question to the owner.
- A council is started from Claude or Codex. Gemini takes part as a voice; the script refuses `--host agy`.
- A program called into a council cannot start a council (the script refuses).

## Before starting: models and setups

Run `python3 tools/council.py status --host claude|codex`. It checks, with one tiny call per model, which of the
models listed in `tools/council.json` (best for an investigation first) answer right now, reads Codex's plan use from
its session logs, and prints setups. Show the owner the result in plain words and ask which setup and which effort:

- which models answer now and which do not, per program, with the reason in plain words (reached its limit, not
  logged in, did not answer);
- setup A (the strongest model of each program that answers now), setup B (one step cheaper), and, when a program
  has no model that answers, the same setups without it — the owner decides whether to continue without it. The
  host's own program is not checked and shows as `session`: its voice is the session itself, on the model that
  session runs; a setup cannot change it. Say which model that is;
- effort: low (two rounds, 300 words an answer), medium (up to three rounds, 450 words), high (up to three rounds,
  600 words, deepest reasoning).

Keep the model list in `tools/council.json` current: the names there are the ones each program's own command line
accepts. The availability check itself costs tokens (measured once: about 600 per Claude model, 17 thousand per Codex
model, most of them cached, 11 thousand per Gemini model).

## The rounds

The session that starts the council is the HOST and is one of the voices. It writes its own answers into files and
hands them to the script, which calls the other programs in the background, read-only.

0. **Question packet.** Write the question in at most 600 words: what is asked, what is already established (with
   sources), which files to read. Do not paste files. Do not put your own conclusion in it.
   `council.py start --host H --question FILE --setup "..." --effort E --owner-approval "the owner's words" --name short-name`
   A round's calls run in a detached worker. `round` and `wait` wait for it up to 100 seconds (`--wait`), under the
   two minutes a session's own command gets by default. If one prints `STILL RUNNING`, or the session's command is
   cut off, nothing is lost and the round is still running: call `council.py wait --run DIR` again until the result
   comes. Do not hand the answer in again and do not start another council. If the worker was stopped,
   `round --run DIR` without `--answer` runs only the missing calls. `show --run DIR` prints the state and every
   answer so far. `CANNOT TELL` means the run folder cannot be opened from where the command ran: run `wait` outside
   the sandbox, and hand nothing in again.
   In Codex, `status`, `start` and `round` each need the owner's approval to run outside the sandbox (they reach
   the other programs or write the run folder); `wait` and `show` only read and may run inside it.
1. **Separate answers.** Write your own answer BEFORE seeing the others, then `council.py round --run DIR --answer FILE`.
   The others answer in parallel without seeing anyone.
2. **Cross-check.** Open the sources the others cite. Write AGREE or DISAGREE per claim that could change the
   conclusion, say where your round 1 was wrong, then a paragraph headed PROPOSED COMMON CONCLUSION and a last line
   `VERDICT: AGREE` or `VERDICT: DISAGREE …`. Hand it in the same way. The others see both round-1 answers and your
   cross-check, and give their verdict on the proposed conclusion. All AGREE → the council is done.
3. **Joint solution** (only after a disagreement, only at medium or high effort). Write the joint draft: one solution,
   or the split with the one check that settles it. The others answer `VERDICT: SIGN` or `VERDICT: DISPUTE …`.

Nobody edits code, runs tests or builds during a council. A check that needs a test is named in the report as the
thing that would settle the point; it is not run.

## Which files a called voice opened

`council.py files --run DIR [--inside FOLDER ...]` reads each called program's own record of its conversation and
lists every path named in its tool calls, the git commands and any `../` path. With `--inside` it prints only the
paths outside those folders (the run folder is always allowed). The result is also saved as `files-opened.txt` in
the run folder. Use it after a council whose voices were told to read only certain files (a known-answer case:
[cases/README.md](cases/README.md)). A path named in a command counts as opened, so the list is the outer limit of
what a voice read. A program whose record is not found is reported as NOT KNOWN, never as clean. The host's own
files are not in this list: the host is the session itself.

## When a program does not answer

The council never stops to wait. Every call has a time limit (`tools/council.json`: 7, 12 and 20 minutes for low,
medium and high effort); at the limit the program and everything it started are killed. A call that fails or comes
back empty is tried once more in the same conversation; a call that timed out, hit a limit or has no login is not
tried again, because that would repeat. A program that still gives no answer is LEFT OUT of the rest of that council,
the script prints a line starting `LEFT OUT:` and the council continues with the voices it has. If no other program
answers at all, the script says so and ends; the host's own answer is then one program's reading, not a council's.

Report back every time: the first lines of the report name the program that was left out, in which round, and why in
plain words (did not answer in time, reached its limit, is not logged in, gave no answer), and say that the result is
the reading of the remaining programs only. Before a council starts the choice is still the owner's: `status` shows
a program that does not answer and the owner chooses the setup.

## The report

First line: the joint conclusion, or "the council is split on …". Then **Checked** / **Not proven** / **Not looked
at**, one line a claim with its source. Say which voices took part and with which models, name a dropped program,
give the token line the script printed and the run folder. A split is reported as a split, with the one check that
settles it: never as a vote, and never resolved by the host alone. The council's conclusion is evidence for the
owner's decision; it authorizes no implementation, test or merge.

## Settings

| Setting | What it changes |
| --- | --- |
| `tools/council.json` → `models` | the models tried for each program, best first |
| `tools/council.json` → `effort` | rounds, words an answer, time limit for low, medium, high |
| `tools/council.json` → `project_rules` | a file of project rules named to every voice (empty: none) |
| `MAD_COUNCIL_RUNS` | where runs are saved (default `<project>/.mad/council`) |
| `MAD_COUNCIL_READ_ROOT` | the folder a called Gemini may read (default: the project) |
| `MAD_CLAUDE_CONFIG_DIR` | the config folder of a second Claude account, when the council should use it |
