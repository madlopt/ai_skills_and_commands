# mad- AI commands

**Run a long project across Claude Code, Codex and Gemini, and keep a record of who owns each task, which checks ran, and where the next session should resume.**

### When to choose these commands

Matt Pocock’s skills offer focused engineering practices such as debugging. Addy Osmani’s agent-skills cover the
development lifecycle from specification through release. Lauren Tan’s pstack offers engineering playbooks,
including multi-model review. Those are useful starting points for how an agent should approach a piece of work.
[Matt Pocock’s skills](https://github.com/mattpocock/skills) · [Addy Osmani’s agent-skills](https://github.com/addyosmani/agent-skills) · [Lauren Tan’s pstack](https://github.com/cursor/plugins/tree/main/pstack)

**Choose mad- when your main problem is coordinating work across chats and programs.** For example, when a Codex
chat fills up halfway through a task, the handoff records its worktree, commit, scope and next action. The successor
checks the receipt before taking ownership. When a diagnosis is disputed, a council can ask Claude, Codex and
Gemini for independent answers, cross-check them and preserve a disagreement in its report. For a test decision,
the runner records the commands, inputs and results so the next worker can inspect what actually ran.
[Handoff protocol](docs/workflow/CONTINUITY.md) · [Council rounds](docs/workflow/COUNCIL.md) · [Verification receipts](docs/workflow/VERIFY.md)

These are differences in workflow. Comparative speed, cost and code quality have not been benchmarked against
the three packs. The support and testing limits for the public release are listed under [Status](#status).

The problems they answer:

| Problem | Command | What it does |
| --- | --- | --- |
| One model is confidently wrong about a hard question | `/mad-council` | Claude, Codex and Gemini answer the same question separately, cross-check each other, and end with one joint conclusion or a stated split. No API key: it runs on your plans. |
| "Found the cause" three times, three different causes | `/mad-investigate` | A procedure for evidence: what is observed, what is proven, what is only likely. A report ends as proven or not proven, never in between. |
| Sessions run the whole test suite for a one-line change, or nothing | `/mad-verify` | Choose a test plan or preauthorize named fast checks with a shared time budget. The runner saves the results. |
| A new chat knows nothing about the task | `/mad-resume` | Tasks live in files. A session reads a short current-state block, checks Git, and continues. |
| A chat fills up and the program summarizes it | `/mad-next` and the continuity hooks | Context is measured, the session saves in time, and a fresh chat takes over the same task. |
| Five sessions, three programs, no overview | `/mad-ceo` | One board: limits, who works, who waits for you. You answer and order every session from one chat. Costs no tokens while it watches. |
| Dozens of leftover worktrees | `/mad-cleanup` | Removes only worktrees that are finished, merged, clean and unused; lists the rest with reasons. |

## The four that matter most

### Handoff: the work goes on when a chat is full

Install this one first if you keep losing context or hitting the context limit of a session. Normally a full chat
is compacted: the program replaces the conversation with its own summary, and decisions, failed attempts and your
exact words are lost. Here the context is measured after every tool call. Before the chat is full, the session saves
the state of the task to a file, and a fresh chat takes over the same task by itself.

- **Auto-handoff and auto-continue.** Claude starts the next session in the background, with Remote Control, so you
  can open it from another device; Codex opens the next chat. That session hands off again when it fills up, and so
  on for up to twelve hours. You read results instead of restarting chats and retelling the task.
- **It stays under your control.** A chain never answers a question that waits for you and approves nothing. It
  stops when the task is done, when it needs you, on an error, or when you interrupt it.
- **The next chat gets the task record.** The next chat starts from the saved record: what was asked, what is done, the exact next
  step and your own words. It does not start from a summary of a long conversation.
- **Handoffs start with a bounded task record.** The measuring itself is a local script, not a model call: it costs
  no tokens.
- **Recommended: turn automatic compaction off.** The continuity hooks do it for the project: they refuse
  compaction, and the session hands off instead. In Claude Code you can also switch Auto-compact off in `/config`.
  Do both together: without the hooks a full chat simply stops.

The commands are `/mad-resume` and `/mad-next`; the hooks are installed by `tools/continuity/install.py`; the
procedure is [docs/workflow/CONTINUITY.md](docs/workflow/CONTINUITY.md).

### Coordinator: all your tasks from one chat

With several sessions at work you end up walking from chat to chat to see who is stuck and who waits for you.
`/mad-ceo` turns one chat into the place where you run everything:

- **You see it all at once.** Every Claude, Codex and Antigravity session of the project: who works, who waits for
  your answer and with which question, who stopped, and how much of each plan's limit is used.
- **It starts sessions for you.** "start task 7" starts a background session on that task, on Claude, Codex or
  Antigravity. Name no program and it picks Claude or Codex, whichever has more of its limit unused.
- **You answer and order from there.** "3: yes" answers the third waiting session; "stop 2" and "move 4 to claude"
  do what they say. Your words reach the session exactly as you wrote them.
- **It works through your list.** Give it "list: 7, 9, 12" and it starts the next task when a session has finished
  and a limit allows.
- **Watching costs no tokens.** The board is a local script that reads the programs' own files. It wakes the chat
  only when something needs you, and can alert your phone.

The procedure is [docs/workflow/CEO.md](docs/workflow/CEO.md).

### Investigation: a cause you can rely on

Ask an AI session "why is it slow?" and it names a cause with confidence; the next session names another one, just
as sure. `/mad-investigate` makes the session keep apart what it observed and what it concluded, list every cause
that could explain the facts, and try to disprove each one. A report ends in one of two ways only: **proven** (the
problem was switched on and off by changing that one cause) or **not proven**, with the one check that would settle
it. You stop paying for fixes of causes that were guesses.

### Council: three models instead of one

One model can be confidently wrong, and asking it again repeats the mistake. `/mad-council` gives the same question
to Claude, Codex and Gemini separately, makes them check each other's sources, and ends with one joint conclusion,
or with an honest split and the check that settles it. It runs on your subscription plans with no API key, and
only after your yes, because it spends the limits of three plans.

In the texts "the owner" means you: the person the sessions work for.

## Quick start: give this prompt to your AI

The simplest way. Open Claude Code or Codex in your project and paste this. The session reads this repository, asks
what you need and sets it up:

```text
Install the mad- commands from https://github.com/madlopt/ai_skills_and_commands into this project.

1. Clone that repository into a temporary folder and read its README.md.
2. Check the requirements on this machine (Linux or macOS, Python 3.11 or newer, Git, jq) and tell me what is missing.
3. Ask me which of the problems in the README's table I have and which programs I use (Claude Code, Codex,
   Antigravity).
4. Run its install.sh for this project. It never overwrites an existing file.
5. Run the tests listed under "Status" in the README and show me the result.
6. Add the two lines from the README's "Install by hand" to this project's instructions (CLAUDE.md, AGENTS.md).
7. Only if I want a handoff before the context fills: explain what tools/continuity/install.py changes on my
   machine (the README says it), and run it after my yes.
8. Ask me for my real tasks and put them into docs/tasks/README.md in place of the example.
9. Tell me in a few lines which commands I can use now and how to start each one.

Do not commit anything, and change no file outside this project without asking me.
```

## What is in the folder

```text
skills/            the seven commands (SKILL.md each), for .claude/skills and .agents/skills
docs/workflow/     the procedures the commands follow
  COUNCIL.md  INVESTIGATE.md  VERIFY.md  SESSION.md  CONTINUITY.md  CEO.md  STORAGE_CLEANUP.md  cases/README.md
docs/tasks/        the task list, an example record and an empty task record
tools/             the scripts (Python 3, standard library only)
  council.py council.json          the council
  checkrun.py checkrun-example.json   the test runner bound to the owner's choice
  ceo.py                           the board
  storage_cleanup.py               the worktree cleanup
  continuity/                      context measurement, registration, handoff, hooks installer, status line
  test_*.py                        the scripts' own tests
install.sh         copies all of it into a project
```

## Requirements

- Linux or macOS. The scripts read process information from `/proc` on Linux and from `ps` and `lsof` where there
  is no `/proc` (macOS and the BSDs ship both). Windows is not supported directly (the scripts use `fcntl` file locks
  and POSIX process groups); inside WSL it is Linux, which has not been tried.
- Python 3.11 or newer as `python3`. On macOS the system `python3` can be older: `brew install python`. A script
  started with an older Python says so and stops.
- Git, and `jq` for the status line (`brew install jq`, `apt install jq`).
- The programs you want to use, logged in on their subscription plans: `claude` (Claude Code), `codex`, `agy`
  (Antigravity). Each command works with the programs that are present; the council needs at least two.

## Install by hand

```sh
git clone https://github.com/madlopt/ai_skills_and_commands
cd ai_skills_and_commands
./install.sh /path/to/your/project      # add missing files and record package fingerprints
cd /path/to/your/project
python3 tools/continuity/install.py     # optional: the continuity hooks and the status line
```

The last line is needed only for measuring the context and for the automatic handoff; every command works without
it. Know what it changes before you run it:

- it adds hooks to `.claude/settings.json` of the project and to `~/.codex/hooks.json` in your home folder. That
  one file serves all your Codex projects: the hooks do nothing in other projects, and installing in a second
  project moves them to that one;
- it sets a status line for Claude when the project has none;
- from then on compaction is blocked in this project (in Codex your own manual `/compact` stays allowed): a full
  chat hands the task to a fresh chat instead;
- every file it changes is backed up first under `.mad/continuity/install-backups/`.

The scripts expect this layout inside your project: `tools/`, `docs/workflow/`, `docs/tasks/`. Runtime files go to
`.mad/` in the project; keep it out of Git. Then add two lines to your project's instructions (`CLAUDE.md`,
`AGENTS.md`):

```text
Tasks, resume and handoff follow docs/workflow/SESSION.md. Tests follow the owner’s selected plan or named fast-check policy in docs/workflow/VERIFY.md.
An answer delivered by the coordinator chat is the owner's answer (docs/workflow/CEO.md).
```

### Upgrading an existing project

From a fresh copy of the package run:

```sh
./install.sh --preview /path/to/your/project
./install.sh --upgrade /path/to/your/project
```

Preview writes nothing. Upgrade refreshes files that still match a recorded package version and preserves local
edits. The installer recognizes the original public release even if the project has no install manifest.
Review any files marked KEEP manually. Plain install only adds missing files. Neither upgrade nor preview enables
hooks. To opt in to routine checks, see the [project fast-check policy](docs/workflow/VERIFY.md#optional-project-fast-checks).

## Using the commands

**`/mad-council`** — ask for it ("hold a council on why the import is slow"). The session shows which models answer
now and asks which setup and effort you want; nothing starts before your yes. Keep the model names in
`tools/council.json` current.

**`/mad-investigate`** — "investigate why …". The report comes in three parts: Checked, Not proven, Not looked at.

**`/mad-verify`** — "verify this change". Preauthorized checks use one time-limited batch. For other checks you get a short menu; answer with the option's name. `none` is always
offered and is a valid choice.

**`/mad-resume`** — `/mad-resume` shows the task list; `/mad-resume 12` starts on task 12. Describe your tasks in
`docs/tasks/README.md` first (one line each, see the file).

**`/mad-next`** — Codex only. "Continue in another session" starts one fresh Codex chat on the same task from the
saved record. With the automatic handoff on, a Codex session does this itself when its context is nearly full.

**`/mad-ceo`** — run it in one Claude chat and leave that chat open. Answer a waiting session with "3: yes"; order
"start task 7 on codex", "stop 2", "move 4 to claude", "list: 7, 9, 12". The chat tells you the board in plain
words; underneath, the script prints this (an example with made-up sessions):

```text
LIMITS
  Claude, 5 hours: 41% used, resets in 1.9 h
  Claude, week: 62% used, resets in 3.5 days
  Codex, week: 55% used, resets in 2.1 days
  Antigravity: not readable yet
MACHINE  load 1.1 now, 1.2 over 5 min, on 8 processors; memory 8 of 31 GB
SESSIONS (4 listed; 2 more finished their turn with no question in the last 72 h)
  [3f9a1c22-7b1e] Claude · task 13 rename-fields (Mad 13 · rename-fields) · WAITS FOR YOU, silent 4 min
      Task merged. 1. Shall I also rename it? Answer yes or no.
  [c81d07aa-0e4f] Claude · task 7 login-page (Mad 7 · login-page) · STOPPED WITHOUT A QUESTION, silent 10 min
      I saved a note.
  [019a7e40-55cd] Codex · task 9 search-index · HANDOFF NOT FINISHED, silent 20 min
  [77b2d9f0-a13c] Antigravity · task 12 cache-keys · WORKING
```

**`/mad-cleanup`** — `/mad-cleanup` previews, `/mad-cleanup clean` removes.

## Settings

Everything works without settings when the scripts sit in `<project>/tools/`. Environment variables for other
layouts:

| Variable | Meaning | Default |
| --- | --- | --- |
| `MAD_PROJECT` | the project folder | the folder above `tools/` |
| `MAD_WORKSPACE` | the folder sessions are started in, when it is above the project | the project |
| `MAD_STATE` | runtime files | `<project>/.mad` |
| `MAD_CLAUDE_CONFIG_DIR` | config folder of the Claude account to use, when you have a second one | `CLAUDE_CONFIG_DIR`, then `~/.claude` |
| `MAD_MAIN_BRANCH` | the branch finished work is merged into (cleanup) | `main` if it exists, else `master` |

`tools/continuity/policy.json` turns automatic handoff on or off per program. Each procedure lists its own settings.

## Status

These are generic copies of scripts that ran in daily use in one private project. Paths, names and settings were
changed to make them generic. The generic copies were installed into an empty project on Linux: their tests pass
there. A legacy-to-current upgrade preserved an edited skill and refreshed its untouched copy. A named fast check
ran from a linked worktree, and a manual Codex binding recorded the correct engine. The board, cleanup preview
and resume commands also run. **A real council, a real handoff and the
board with live sessions have not been run from the generic copies yet.** Run `python3 scripts/test_install.py` from the package checkout to verify installation and upgrades.
Run these checks from the installed project:

```sh
python3 tools/test_council.py
python3 tools/test_ceo.py
python3 -m unittest discover -s tools -p test_checkrun.py
python3 -m unittest discover -s tools -p test_storage_cleanup.py
cd tools/continuity && python3 -m unittest test_continuity test_early_handoff test_next_session
```

Known limits:

- macOS: the route without `/proc` (`ps`, `lsof`, `sysctl`, `vm_stat`) is covered by the scripts' tests and passes on
  Linux, where the same commands exist. It has not been run on a Mac yet.
- The programs change their log formats and command-line flags. `ceo.py`, `council.py` and `tools/continuity/` read
  those formats and will need updates when they change.
- Antigravity's plan limits cannot be read by the board, and the Antigravity hook adapter for continuity is not
  included.
- `/mad-next` creates chats through the Codex app's own tools; it is Codex only.
- Finding candidate tests for a change is left to your project (`/mad-verify` needs only a proposal).
- A [worked investigation case](docs/workflow/cases/report-cache.md) and [separate scoring key](docs/workflow/cases/README.md) are included. Its fixture illustrates the method; it does not measure agent performance.

## Help wanted

Concrete updates that would make these better for everyone:

1. **Council:** support for more programs than the three; current model lists; a Windows-compatible file lock;
   known-answer cases that show when a council beats a single model and when it does not.
2. **Investigation:** cases from your own projects (a wrong report and its later correction), and results of running
   the procedure against them.
3. **Verify:** a candidate finder per language — given a diff, list the tests that import the changed files — for
   Python, TypeScript, Go, Rust.
4. **Board:** reading Antigravity's limits; fixes when Claude Code or Codex change their session files; a run
   of the tests and of the board on a Mac, with the output.
5. **Continuity:** an Antigravity hook adapter; a handoff for Claude that does not need Remote Control.
6. **Cleanup:** configurable places where worktrees live.

A report of what broke on your machine, with the command and its output, is as useful as a fix.
