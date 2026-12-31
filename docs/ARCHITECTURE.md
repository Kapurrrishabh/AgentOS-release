# AgentOS: architecture

This document explains how AgentOS is built, which rules the code keeps, and why. It is for a developer who starts on the project, and for an outside reviewer who wants to judge the design.

31 December 2026, version 0.3.5. What is new is marked with its version. 0.3.5 has passed two internal reviews of what is new in it, and its tests on a Mac, on Linux and on Windows. All reviews so far were made by AI agents that had not written the code. Neither the external Codex Reviewer nor a human has accepted these versions. Results with numbers: [STATUS.md](STATUS.md). How to use it: [USER_GUIDE.md](USER_GUIDE.md).

1. [The idea](#1-the-idea)
2. [The parts](#2-the-parts)
3. [The life of a request](#3-the-life-of-a-request)
4. [Who does the work](#4-who-does-the-work)
5. [The plan of a lead](#5-the-plan-of-a-lead)
6. [Data](#6-data)
7. [Security](#7-security)
8. [Rooms for agents and checks](#8-rooms-for-agents-and-checks)
9. [Rules that must not break](#9-rules-that-must-not-break)
10. [Limits of resources](#10-limits-of-resources)
11. [How to extend it](#11-how-to-extend-it)
12. [Build, test and release](#12-build-test-and-release)
13. [Decisions](#13-decisions)
14. [Parked](#14-parked)
15. [Known weak points](#15-known-weak-points)

Paths of code are below `backend/app/`, unless they begin with another folder.

## 1. The idea

AgentOS is a program for the terminal on a Mac with Apple silicon. A person says what should change in a project. AgentOS decides who does it, lets them work in a separate copy, runs the tests, shows the change, and merges only after a yes.

Strong AI models are good and use up a small quota. Free models cost nothing, are limited by the day, and their providers may read what is sent. Between them stands an ordinary program, not a model. It plans the steps, measures what can be measured, keeps the records and enforces the limits. **No model has to be believed, and no model can grant itself a right.**

Four facts shape the design. It is made for one person on one Mac with 8 GB of memory, so there is no server and no Docker. Nothing may cost money by itself. Agents make mistakes, and a text can talk them into things. And people at free providers may read what is sent.

## 2. The parts

```mermaid
flowchart TB
  person["Person at the terminal"] --> tui["Terminal and commands"]
  tui --> strategy["Strategy: who does the work, and why"]
  strategy --> engine["Workflow engine: steps and dependencies"]
  engine --> senior["Senior run"]
  engine --> free["Free layer: delegation and inference"]
  engine --> research["Research: search and pages"]
  policy["Data policy"] --> senior
  policy --> free
  policy --> research
  senior --> agents["Codex, Copilot, Antigravity"]
  free --> hosted["Free models on the internet"]
  free --> local["Ollama on this Mac"]
  agents -. "small jobs over MCP" .-> free
  senior --> copy["Separate copy: a Git worktree"]
  free --> copy
  copy --> checks["Checks in the macOS sandbox"]
  checks --> proposal["Proposal, bound to the hash of the change"]
  proposal --> person
  db[("SQLite")] --- engine
  db --> memory["Project memory: context files, graph, findings, lessons"]
  memory --> engine
```

| Folder or file | What it does |
|---|---|
| `cli*.py`, `automation.py` | The `agentos` commands (Typer), `--json` output for scripts |
| `tui/` | The interactive terminal. `shell.py` is the loop |
| `routing/` | Way of working, forecast of cost, choice of a senior, quotas |
| `orchestration/` | Kind of request, contract of a step, plan of a lead, measurable conditions |
| `workforce/` | Workflow templates, steps side by side, permission modes |
| `services/` | The work itself: senior runs, delegated steps, lessons, hooks, pictures |
| `delegation/` | A job for a free model, and the check of its answer |
| `inference/` | Free and local models: router, worker pool, limits, seven providers |
| `providers/` | Coding agents: Codex by its SDK, Copilot and Antigravity over ACP (Agent Client Protocol), API models at senior level |
| `workspaces/` | Ownership of files, checks, proposals, merge, undo |
| `security/`, `credentials/` | Data policy, file policy, sandboxes, redaction, clean Git calls; keys in the Keychain |
| `memory/` | Context files, knowledge graph, findings, record of what was sent |
| `mcp/` | Server for other programs over MCP (Model Context Protocol), 21 tools |
| `research/`, `tools/` | Web search, page retrieval, tools that workers may use |
| `database/`, `backend/alembic/versions/` | Tables, upgrade, backup, restore; 15 migrations |
| `core/` | States of a step, resource limits, owners of a process |
| `observability/`, `evaluation/`, `tests/` | Log and overviews; runs with hidden tests and release gates; 139 test files |

The product has about 103,000 lines of Python without tests, `services/` alone 25,000. AgentOS opens no port for other computers. There is no background service and no timer.

## 3. The life of a request

```mermaid
flowchart TB
  ask["Person types a request"] --> clean["Keys are taken out"]
  clean --> known{"Class of the project known?"}
  known -- "no" --> ask2["Ask once who may read it"]
  ask2 --> way
  known -- "yes" --> way["Choose the way of working, show reason and forecast"]
  way --> steps["Write the steps into SQLite"]
  steps --> who{"Who does this step?"}
  who -- "free model" --> gate["Data policy and last look at the message"]
  who -- "senior" --> yes{"Yes for this senior?"}
  yes -- "no" --> wait["The step waits"]
  yes -- "yes" --> work
  gate --> work["Work in a separate copy, only in released files"]
  work --> test["Run the checks in the sandbox, after a yes"]
  test -- "failed" --> repair["Limited repair, then the person decides"]
  repair --> test
  test -- "passed, or no checks" --> show["Show the change and what nobody checked"]
  show -- "send back with a reason" --> work
  show -- "accept" --> hash["Compare the hash of the change again"]
  hash --> merge["Merge into the local branch"]
  merge --> learn["Update project memory"]
```

| Step | What happens | Who decides | Code |
|---|---|---|---|
| Input | Only a person may give work. Keys are taken out first | program | `tui/shell.py`, `security/typed_secrets.py` |
| Class | AgentOS asks once for each project who may read it | **person** | `security/data_policy.py` |
| Kind | Rules find the kind of work. A free model may read a long request that does not sound private | program | `orchestration/intent.py`, `services/request_kind.py` |
| Way | One of four [ways of working](#4-who-does-the-work) | program, or a setting of the **person** | `routing/strategy.py` |
| Steps | Each gets a contract: goal, files, risk, what "done" means. It names no provider | program | `workforce/workflows.py`, `orchestration/contract.py` |
| Start | Data policy, yes for a senior, free memory and disk space | **person** for a senior | `services/coding_run_service.py`, `services/senior_yes.py` |
| Files | The person names what may change. Each file has one owner | **person** | `workspaces/ownership.py` |
| Work | In a Git worktree on a branch of its own. AgentOS checks and writes the answer of a free model | model | `services/workspace_service.py`, `delegation/patch.py` |
| Checks | The project's own tests, in a clone that is thrown away | **person** allows each command | `workspaces/verification.py` |
| Proposal | The change, what was measured, what is open. An approval holds for exactly this change, for 24 hours | **person** | `workspaces/proposals.py` |
| Merge | Local, of the reviewed commit. Protected branches need one more word. Nothing is pushed | program | `workspaces/integration.py` |
| After | `/undo` makes a new commit. A correction can become a lesson | **person**, program | `workspaces/undo.py`, `services/lessons.py` |

A step has one of 16 states with fixed transitions (`core/task_state.py`). After a crash the next window finds steps whose process is gone, ends agents that were left behind, and offers to go on.

## 4. Who does the work

| Role | Who | Does | Never does |
|---|---|---|---|
| **Senior** | Codex, GitHub Copilot, Google Antigravity, on the person's account | Plans, judges, writes what others could not | Begin without a yes (default, `AGENTOS_ASK_BEFORE_SENIOR`) |
| **Strong free model** | One of six Gemini models, if a person allowed it with `--senior` | A whole task in one answer | Security work without a yes for this request |
| **Small free or local model** | Allowed models of Groq, Gemini, SambaNova, OpenRouter, Cloudflare, NVIDIA, or Ollama on this Mac | Reads, answers small questions, writes single parts | Hand out work, touch files, run commands |

| Way of working | Who writes | When `auto` takes it |
|---|---|---|
| `senior` | One senior, from beginning to end | The rule. Always for security, access, secrets and personal data |
| `tree` | A senior plans and judges, free models write the parts | If it was as good and clearly cheaper in measured runs. Today only for texts |
| `hybrid` | A senior writes the code, free models write texts and data | Not yet, because nobody has measured it |
| `ladder` | One strong free model does all of it, a senior only if that fails and after a yes | Only with `free_first` (from 0.3.3). Else the person chooses it |

`auto` asks no model. A way other than `senior` needs at least 5 measured runs of 3 different tasks, may be at most 2 points worse, and has to be at least 15% cheaper. Doubt leads to `senior`. AgentOS does not change a way that the person has fixed, with one exception: on the ladder, a request that sounds private goes to a senior, after a yes. When a request has used 1.2 times the upper end of the forecast for one senior, AgentOS stops correcting by itself and asks. This works only with agents that report what a turn has used, such as Codex.

**The ladder** (`tui/ladder.py`, `services/whole_task.py`). The model gets the request and the files of the project in one message and answers with whole files. AgentOS writes them into the copy and runs the tests. There are at most three messages: the answer, once more if it cannot be used, and one repair. A busy or used-up model is replaced by the next allowed one. Then the person chooses: a fresh try, a senior, or stop. The senior starts from the project as it was and never sees the failed work.

**`free_first` (from 0.3.3)** lets `auto` take the ladder by itself for programs. It is a trial and off by default. The project has to be `PUBLIC`, a strong model has to be allowed and have enough requests left today, and the request must not sound like a security hole, access or personal data, unless the person has seen all of it and called it harmless (that question comes from 0.3.4). It goes by words and misses many reports in plain sentences. Whether it is better than `auto` without it is not measured.

**Single choices.** `inference/router.py` first excludes every model that may not or cannot do a small job, then scores the rest. `routing/coding_agent_router.py` lets the author correct a change and another senior review it; then quota counts. Every choice is saved with its reasons.

## 5. The plan of a lead

In the way `tree`, a senior acts as lead. It writes one plan for any kind of task, and AgentOS does the rest (`orchestration/tree.py`). The plan is a few sentences for the person, then one JSON object after a line that says `TREE:`.

| Field | Meaning | At most |
|---|---|---|
| `parts` | **Who makes what.** A job for one free worker, with files of its own. `after` names parts that must be ready before. `drafts` asks for several versions of one short text | 6 parts, 3 drafts |
| `checks` | **What "done" means,** if a program can measure it: words, spoken seconds, columns, required content, length of a video (`orchestration/outcome.py`) | 40 |
| `questions` | What no program can measure, as yes/no questions. Yes is the good answer | 12 |
| `programs` | **What has to run** to make the result, such as a computed table. A worker writes the script. `needs` and `creates` name its files | 6 |
| `later` | Next stages of a task that is too large for one plan | 8 |

AgentOS repairs a plan before anybody works with it. Two parts with the same file become one. A file that only a program can make is taken from a worker. A script that nobody writes gets a part. A new file that would replace an old one gets a free name. A length that the person named and the lead forgot is measured all the same. Conditions without sense are left out. If the parts do not hold together, there is no plan. A plan by a free model never hands out work.

Then come the gates. What fails goes back down to a free model, not up to the senior.

| Gate | What is checked | By whom |
|---|---|---|
| Lead to worker | Files, order, nothing that steers other tools | program |
| Worker to AgentOS | Form, scope, secrets, syntax, every measurable condition | program |
| Worker to lead | The questions, each sentence against the facts, the project's tests | another free model, program |
| Run of a program | Did it run, do the files open and fit | program, after a yes |
| Lead to person | The result, then all conditions again. A free model names doubts | senior, program |

Up to three workers write at once. The lead gets the result, the measurements and the open questions, and answers with exact edits. "Checks passed" is said only for what was measured.

## 6. Data

**SQLite is the only record of state.** It has 36 tables and runs in WAL mode (write-ahead log: reading goes on while another window writes). It checks foreign keys and waits five seconds for a lock. Every change of the tables is an Alembic migration.

Everything lies in `~/Library/Application Support/AgentOS/`, on Linux in `~/.local/share/AgentOS/`, or where `AGENTOS_HOME` points.

| Place | Content | Can be made again |
|---|---|---|
| `agentos.db` | Projects, steps, sessions, approvals, checks, usage, audit log | **no** |
| `config/policy.json`, `projects/<id>/settings.json` | Permission mode, limits; class and settings of a project | no |
| `projects/<id>/worktrees/`, `set-aside/` | Separate copies, and work that was put aside instead of deleted | no |
| `projects/<id>/memory/`, `context/`, `rules/` | Context files, and what the person wrote into them | partly |
| `projects/<id>/graph/` | Knowledge graph (LadybugDB) | yes |
| `projects/<id>/snapshots/` | Versions of files that a model got, at most 64 MB | not needed |
| `logs/agentos.jsonl` | Log without keys, 5 MB for each file | not needed |
| `backups/` | Copies of the database, with a zip file of memory, workflows and settings | |

Keys lie in the macOS Keychain; on Linux in the key store of the desktop, in WSL in a file that Windows locks ([section 8](#8-rooms-for-agents-and-checks)). Nothing generated goes into the project, unless the person switches the sharing of context files on.

**Events.** When a step, a change or an issue changes, a row goes into `memory_outbox` in the same transaction (`database/events.py`). A projector reads these rows and updates graph and context files.

**Shared memory** (`memory/ledger.py`, `board.py`). AgentOS notes which version of which file each session of a model got, by the hash of its content. A session gets only what is new to it. A finding is tied to the versions of its files and ends when one changes. AgentOS is the only writer, and the claim of a free model stays a claim until a check or a person confirms it. If a note is missing, the file is sent whole. **Lessons** are short rules from corrections of merged changes. They never leave their project.

**Upgrade and way back.** `agentos db upgrade` makes a backup first and leaves a note, so that an upgrade that was cut off is recognised (`database/schema.py`). `agentos db restore` checks the backup and keeps the replaced database.

## 7. Security

### What may leave the Mac

The person sets a class for each project. `security/data_policy.py` is the one place that compares it with the receiver.

| Class | Models on this Mac | Codex, Copilot, Antigravity | Free models | Web search |
|---|---|---|---|---|
| `PUBLIC` | yes | yes | yes, private work only after a yes | yes |
| `INTERNAL`, also if nobody has said anything | yes | yes | only after a yes for this request and model | no |
| `CONFIDENTIAL` | yes | yes | no | no |
| `SECRET`, also if the settings cannot be read | yes | no | no | no |

The part that a model plays changes nothing: a free model at senior level is still a free model. Ollama on another computer counts as the internet.

Every request of a task to a free or local model goes through `inference/worker_pool.py`. **One function, `_refused`, says whether a model on the internet may get it:** the switches (`LOCAL_ONLY`, pictures, damaged settings), the class of the project, the last answer of the person about this request and about each reason why a change was sent back, the models that may not have files of this project, the providers that a question about photos has named, and the reports. It is asked when a model is chosen. **Right before each request is sent comes the complete last look, `_still_allowed`,** because a request can wait for minutes for its place: first whether the person has taken back the model, or cancelled or paused the step or its request (`_taken_back`; when a model is chosen, the router looks at the model, and the scheduler at the step), then `_refused` once more. Whoever adds a rule adds it to one of the two. What is asked there is read anew from the database, but the step itself is not: `alone.move` has to know where this window saw it last. A web search does not go through the pool; it asks the policy, and whether the step is still wanted, before each company and each page (`research/access.py`). `LOCAL_ONLY` does not stop a web search and no senior. A yes, for a model or for photos, is kept with the time when the person was asked and with the class that the project had then. `still_counts` in `security/private_work.py` is the one rule for all of them: a yes counts only as long as the project is not marked for fewer readers, and "a senior" was not answered after it. **Whoever adds another yes that is kept has to use it, at the gate and not only where the question is asked. And whoever adds a question about what leaves this Mac has to keep the "No" as well:** a model that may not have files of the project (`may_have_files`), a request that is left to the seniors (`note_who_does_it` keeps marks of its words, so that a new plan knows it, and `note_left_to_seniors` marks the plan that is there). Three reviews found a "No" that was not kept, or not in a new plan. **Whoever tells a free model of older work asks `requests_left_to_seniors`, by where it comes from.** These sources ask it: earlier wishes (`services/earlier.py`), open issues (`memory/packet.py`), notes and failed attempts (`memory/board.py`), lessons (`services/lessons.py`) and the graph. Decisions do not: the person has accepted them for every model. `_about_left_requests` in `security/reports.py` is the net behind them, for what a senior writes into a plan or a small job. Then AgentOS takes out keys, and compares the finished message with the problems that the person has reported in this project. Six words in a row are enough to hold it back (`security/reports.py`). Files that sound private stay here, and so do lines from them (`services/private_files.py`).

### Boundaries

| Boundary | Rule | Code |
|---|---|---|
| Person | Approve, merge, undo, restore, change settings, give work: only a person. A process that AgentOS started for an agent is refused | `security/person_only.py` |
| Models | An answer is untrusted text. Scope, form, secrets and syntax are checked before anything is written | `delegation/patch.py`, `security/file_policy.py` |
| Agents | Permission modes `READ_ONLY`, `PLAN`, `ASK` (default), `AUTO_EDIT`. What is not understood is not allowed. Commands always need a yes | `workforce/permissions.py` |
| Checks | None runs without a yes that is bound to command, program, folder, configuration and scopes, and that ends after 15 minutes | `workspaces/verification_approval.py` |
| MCP clients | A token for one client and one project, with scopes and an end. The secret lies in the Keychain, the database holds its hash. It is checked at every call. The session name that a caller gives proves nothing. An agent that AgentOS started sees only `delegate_subtask`, and its token ends with the run | `mcp/auth.py`, `mcp/run_access.py`, `mcp/server.py` |
| Web | Only public addresses, fixed after the lookup and checked again at each redirect. Pages are data, not instructions | `research/browser.py` |
| Git | No hooks of the repository, no external diff programs, a clean environment | `security/git.py` |
| Pictures | Only to allowed models at Groq or run by Cloudflare itself, never to Gemini | `inference/free_models.py` |
| The person's own folders | Files are only moved or renamed, after a yes for the whole list, and it can be undone | `services/file_moves.py` |

### Threats

| Threat | Countermeasure | What remains |
|---|---|---|
| A text in a project or page talks an agent into something (the most likely one) | Closed rooms, released files only, a look at the change | It can still do harm inside its files |
| An agent reads other files of the person | [Rooms](#8-rooms-for-agents-and-checks) | The rules of the macOS sandbox are undocumented, and Apple calls the tool deprecated |
| Data leaves through an allowed address | List of addresses, no name lookup inside | The vendor's own address stays open. The program of Codex itself has no filter of AgentOS |
| A key reaches a model | Taken out when typed and before sending. Files with keys go to no free model | Keys without a known form. **A senior can read a tracked `.env`,** because it is in the copy |
| Private words reach a free model | Class, word lists, comparison with reports | Other words, other languages and pictures pass. **For anything about people, set the class** |
| A file goes out that the person refused | "Do not use orders.csv" is respected | Other ways to say it often are not: 35 of 50 such sentences passed in a test on 25 December |
| A test or program does harm | Sandbox, clone, no network, time limit | A check that the person lets out has all rights of the person |
| Settings that run later, such as `.vscode` or a workflow | 55 names are refused, unless the person names the file | `Makefile` and `package.json` are ordinary files |
| A harmful package | `npm ci` reaches only the npm index, install scripts are off, new packages are named | A real package can be taken over |
| An agent approves its own change | The processes above a command are looked at, attempts are recorded | A hurdle and no wall: a detached process gets around it |
| Wrong code that looks right | Tests, second reader for sensitive work, the person | The most frequent harm that was measured |
| Money is spent | Paid use cannot be switched on. The yes for a model ends after 30 days, or at once when it reports a cost | A provider can change its free plan |
| Traces are removed | Triggers in SQLite keep the audit log append-only | Who has the rights of the person can replace the file |

## 8. Rooms for agents and checks

A coding agent with tools runs commands and opens files. The sandboxes of the vendors cover only a part of that, so AgentOS puts a wall around the whole program. Without the room the agent does not start, and no switch changes that.

**The aim:** who holds a sign-in runs no code of a project, and what runs such code has no sign-in and no network. This holds for checks. Agents with tools need their sign-in, so the room has to protect.

| | Codex (its commands) | Copilot | Antigravity | Checks, programs, hooks |
|---|---|---|---|---|
| Wall | Its own sandbox with rules from AgentOS. If Codex does not confirm them, it is not used | macOS sandbox | macOS sandbox | macOS sandbox |
| Reads | The copy, tools of macOS and Homebrew | The copy, macOS, its own settings | The same | A clone or copy, macOS, its tools |
| Writes | Nothing. It dictates edits, AgentOS applies them | The copy, its own records | The same | Only that clone or copy |
| Network | None | `.githubcopilot.com`, `api.github.com` | Four addresses of Google | None. Tests may reach servers on this Mac |
| Keychain | no | yes, for its sign-in | yes, and it may start `security` | no |

**How the room is built** for Copilot and Antigravity (`security/agent_sandbox.py`). Everything is forbidden that is not named.

- It writes only in the copy, in its own records and in a folder for temporary files. In a review it cannot write in the copy either.
- `.git` stays closed. Settings that other programs obey open only if the person named them. A name that is a link opens nothing.
- It reaches one port of this Mac. There a small proxy lets through only the addresses of its vendor, and only with a key made for this run (`security/egress.py`). Names are looked up outside. An empty list lets nothing through.
- `osascript`, `open`, `launchctl` and Docker cannot be started. The Python of AgentOS is locked out, because the Keychain would give it the keys of AgentOS without a question.
- The server for free workers runs outside. The agent reaches it only through the proxy.
- Antigravity consists of two programs that talk over changing ports, so most ports of this Mac are open for it. Known doors such as Ollama, Docker and databases are closed.

Codex has no such room, because two macOS sandboxes cannot be put into each other. If all it needs fits into its message, its session has no tools at all. The web search on the servers of its vendor is switched off in every session (from 0.3.3; before, only in those without tools).

**Checks** run in the sandbox by default (`security/sandbox.py`, `security/clones.py`). `npm ci` is a step of its own with one address. If a suite cannot work closed in, the person can let out one command of one project with `agentos checks outside`. New hooks are closed in too, unless the person adds `--own-rights`.

**What was tried** on 26 December: a probe in place of the agent tried 28 traps for reading, 22 for writing and 16 for the network. The probe and two reviewers found ways out, which were closed. In the end no trap opened in any room, but nobody had looked at the last repair again. The gate for isolation was still open then: a real change by Copilot and Antigravity and the outside acceptance were missing.

**On Linux, and on Windows in WSL 2** (from 0.3.5, `security/linux_fence.py`, `security/fence_run.py`). `bubblewrap` turns the question around: what is not named is not refused, it does not exist. The program gets a world with the folders above, processes of its own and a network of its own with nothing in it, so a test reaches the servers it started itself and no others.

- **The door:** a small relay carries the bytes from the port inside through a socket that is a file to the same proxy outside. Only the proxy decides. For Antigravity that closes the gap with the ports, once somebody has tried it there.
- **A filter for system calls** closes what such a world leaves open. In WSL the most important one is the socket to Windows itself (`AF_VSOCK`), which no network of its own holds back. Also closed: users of one's own inside, `io_uring`, `bpf`, the key ring of the kernel.
- **Names that do not exist yet** cannot be refused there. Settings that others obey are mounted read-only if they are there, and new ones are taken away when the program has ended (`nothing_planted`). In between they lie in the copy, which only programs in the same room read.
- **All ends together:** when the program or AgentOS ends, the kernel ends everything in that world, also what tried to go on in a session of its own.
- If `bubblewrap` is missing or not allowed, that is found out by trying it once, and nothing starts.
- The real Copilot and Antigravity are not offered there. Their rules were worked out on a Mac, and nobody has tried them with an account. The tests run stand-ins of both in the Linux room.

**Keys in WSL** (`credentials/windows_vault.py`). WSL has no key store. The keys lie in one file, each locked with AES-256-GCM together with its name. Windows locks the key to that file for the account that is signed in (DPAPI). As with the Keychain, a program with all rights of the person can ask as AgentOS does; one in a closed room reaches neither the file nor Windows.

**One system or the other:** `app/here.py` says which computer it is, and turns the sentences written for a Mac into those for the other systems. A process is known by what Linux counted since it was started, because the clock of WSL is set again after each sleep of Windows.

**Not chosen:** a program for Windows without WSL. Eleven parts use locks that Windows does not have, and there is no closed room there that needs no administrator. Docker for the closed rooms: on Windows it runs in WSL 2 itself. Docker or Apple's `container` (1 GB and more beside the agent), and a macOS account for agents (stronger, but needs an administrator). For Antigravity the sandbox alone is not enough, so the proposal is to use it only for one's own projects.

## 9. Rules that must not break

These are the invariants of `CLAUDE.md`. Whoever changes one of these places needs a security review.

| Rule | Where the code enforces it |
|---|---|
| SQLite in WAL mode, changed only by Alembic, is the one record. Sessions are short | `database/session.py` (`session_scope`), `database/schema.py`. The product never calls `create_all` |
| All generated data lie in the data folder, folders `0700`, sensitive files `0600` | `paths.py`, `database/session.py`, `security/private_json.py`, `observability/logger.py` |
| Files such as `AGENTS.md` belong to the person | `security/file_policy.py` (`TOOL_SETTINGS`). `services/project_rules.py` gives them to a model only after a yes for this version |
| Modes, ownership, MCP, checks, files and provider boundaries say no in doubt | `workforce/permissions.py`, `workspaces/ownership.py`, `security/file_policy.py`, `data_policy.py`, `policy_service.py`, and the two rows below |
| MCP tokens lie in the Keychain, for one client and one project. The session name of a caller proves nothing | `mcp/auth.py`, `mcp/server.py` (`_require_auth`, `_enforce_project`) |
| Checks are denied by default and need an approval bound to hash, arguments, folder, scope and time | `workspaces/verification_approval.py`, `verification.py`, `security/policy_config.py` |
| An approval is no sandbox | The sandbox is a second wall (`security/sandbox.py`). A check that was let out has the rights of the person |
| `FREE_ONLY` stays | `security/policy_config.py` refuses paid use, `inference/budget_manager.py` and `inference/free_models.py` check each model |
| Small defaults for 8 GB: one coding agent, one local job, one loaded model, two light tools | `core/resources.py`, `config.py`, `inference/config.py` |
| `prompt_toolkit` is a core package, and input without a terminal works | `backend/pyproject.toml`, `tui/prompt.py`. Without a terminal every question counts as no |

## 10. Limits of resources

| What | Default | Where to change it |
|---|---|---|
| Coding agents at once, over all windows | 1 | `AGENTOS_CODING_AGENTS`, up to 3 |
| Ollama: loaded models, jobs at once | 1, 1 | fixed; `AGENTOS_LOCAL_SESSIONS`, up to 4 |
| Memory of a local model | 1.5 GB | `AGENTOS_LOCAL_MODEL_GB`, up to 6 |
| At once: requests to free models, light tools, page downloads | 3, 2, 2 | code |
| Free disk space | warning below 2 GB, nothing begins below 500 MB | code |
| One turn of a coding agent | 15 minutes | `AGENTOS_EXECUTION_TIMEOUT_SECONDS` |
| One check | 5 minutes, at most 30 | `.agentos.json` of the project |
| First sign of life of a strong free model | 60 seconds (90 until 0.3.3), then learned | `AGENTOS_FIRST_SIGN_SECONDS` |
| Small jobs, for each provider and day | 200 requests, 200,000 tokens | `agentos policy set` |
| One request for a whole task | 32,000 tokens, question and answer | `agentos policy set --whole-task-tokens` |

A model that refuses, is overloaded or stays silent gets a pause, and the next allowed one takes over. If none is left, the step waits or a senior is offered. AgentOS never pays instead.

## 11. How to extend it

**A provider of free models.** Write an adapter in `inference/providers/<name>/` for `InferenceProvider` (`inference/base.py`). `_compat.py` helps with interfaces in OpenAI's form. Register it in `inference/discovery.py`, `registry.py`, `config.py`, `worker_pool.py` and `free_models.py` (`HOSTED_PROVIDERS`), and its key in `credentials/registry.py`. Never call `generate` past the worker pool, because the data policy sits there.

**A coding agent.** Write an adapter for `AgentProvider` (`providers/base.py`). Register it in `providers/manager.py` and in `create_coding_adapter` (`services/coding_run_service.py`). It needs a room in `HOMES` (`security/agent_sandbox.py`) and a list of variables in `security/env_policy.py`.

**A command.** For the shell: a Typer function in `cli.py`. For the terminal: a line in `tui/commands.py` and a method `_cmd_<name>` in `tui/shell.py`. What only a person may do calls `only_a_person` first. Then run `make docs`. A test compares the list of commands with the code.

**A setting.** Add it in `config.py`. The comment above it becomes its text in the user guide. An older version refuses a project setting that it does not know and then treats the project as `SECRET`, so the changelog has to say it.

**A migration.** Change `database/models.py`, add a file in `backend/alembic/versions/`, and set `SCHEMA_REVISION` in `database/schema.py`. A test compares both. Only add, if possible. Try upgrade and way back on a copy, never on live data.

## 12. Build, test and release

Python 3.12 or later. The tests run on 3.13 on a Mac and on 3.12 on Linux. The `Makefile` expects a virtual environment in `backend/.venv`.

| Command | What it does |
|---|---|
| `make test`, `make lint` | All tests; Ruff. The last results stand in [STATUS.md](STATUS.md) |
| `make docs` | Writes the lists of commands and settings into `docs/USER_GUIDE.md`, from the code (`scripts/guide.py`, `generate_cli_docs.py`, `generate_settings_docs.py`). Do not edit these lists by hand |
| `make wheel` | Packs the program. The same source gives the same file |
| `make release PREVIOUS=<older wheel or commit>` | Packs it and runs tests, lint, a search for known weak packages, a clean installation and an upgrade. The manifest names each check that did not run |
| `scripts/install.sh`, `scripts/uninstall.sh` | Installs into `~/.agentos/venv-<version>`, after a backup, with packages checked by their hashes. `--plan` only shows it, `--back` returns to the version before. Uninstalling keeps the data |
| `python3 scripts/pack_for_testers.py` | Packs a zip file for testers: program, installer, `CHANGELOG.md`, and the user guide as "READ ME FIRST.md" |

With `--address <https address of the zip file>` it also writes `get.sh` and `install.ps1`, for the installation with one line on a Mac or Linux and on Windows. Each belongs to exactly this package: the checksum of the package stands in `get.sh`, and the one of `get.sh` in `install.ps1`. Put all three files into one release, and name the release in the address: `latest` leaves out pre-releases, and it would not fit the checksum later.

`pack_for_testers.py` packs nothing if there is no `LICENSE`, or if a file holds a name of this Mac or its owner, an e-mail address or something like a key.

**Tests** use a temporary data folder, no Keychain, no real agent and no real model (`tests/conftest.py`). They also change defaults: the class is `PUBLIC`, the way is `tree`, three agents may work, and a senior needs no yes. A test about one of these rules has to switch it back on. Green tests are not enough: one candidate of 0.3.1 passed all 6,052 and was rejected by the review for a privacy fault.

**On GitHub,** `.github/workflows/check.yml` runs lint, all tests in eight parts on a Mac and on Linux, a clean installation on both, and on a real Windows the one line for PowerShell, the closed rooms and whole changes in WSL. It needs no secret and can only read. `.github/workflows/release.yml` begins with a tag such as `v0.3.5`: it packs that version from exactly this source, offers it as a pre-release, and tries the one line from its real address on all three systems. If it fails on one of them, the release becomes a draft again, which nobody else can see. Only the owner pushes a tag, after `check.yml` has passed for the same commit.

**A release** needs full tests, an internal review that tries to break it, a yes of the owner, and a way back. The gates for production stand in [STATUS.md](STATUS.md).

## 13. Decisions

| Date | Decision | Reason | Rejected |
|---|---|---|---|
| 19 Dec | The terminal is the only interface | 8 GB of memory, one person | Web server, dashboard |
| 19 Dec | Copilot and Antigravity over ACP, Codex over its SDK | They offer these | Flags that allow everything |
| 19 Dec | Steps with fixed dependencies, planned by rules | Can be foreseen and explained | Agents that talk to each other freely |
| 19 Dec | A worktree for each writing step, one owner for each file, approval bound to the hash of the change, no push | Nobody disturbs the others, and no later change slips through | Working in the project itself |
| 19 Dec | Coding agents and free models have separate interfaces | Small jobs would waste sessions and quota | One kind of provider |
| 19 Dec | `FREE_ONLY`. An unknown price is not free | No bill by surprise | Paid fallback, trial credit |
| 19 Dec | SQLite is the truth. Graph and Markdown are made from it | Three stores cannot share one transaction | Redis, PostgreSQL, vector database |
| 20 Dec | Data leave the project folder. Old databases come in only on request | Generated files blocked merges | A silent import |
| 22 Dec | API models may work at senior level, if a person allows it | The quotas of the agents run out | Use without a daily limit |
| 24 Dec | Pictures never to Gemini, a browser without sign-in, moving files always asks | The owner's answers to three questions | Signed-in accounts, forms, deleting |
| 26 Dec | Shared memory by the hash of content | Repeated context cost credit | Memory products, embeddings, whole transcripts |
| 26 Dec | One senior is the rule, the tree has to earn its place | 15 tasks: tree 963,130 units and 69% of hidden checks, one senior 648,258 and 90% | Choice by size, by a free model or a learned model |
| 26 Dec | Agents and checks in closed rooms by default | Agents had all rights of the person | Docker, a macOS account for agents |
| 27 Dec | The ladder: one strong free model first, in one message | No senior credit. In a dialogue each step sent everything again | Vector search, tests by free models as a gate |
| 27 Dec | Four classes. No free model until the person has spoken | Private data could reach free models in 0.2.0 | Judging by words alone |
| 27 Dec | A yes before every senior, for this agent and request | The credit belongs to the person | Seniors that begin by themselves |
| 29 Dec | Each finished message is compared with reported problems, at one place | Closing single ways had failed twice in review | Rules at each door |
| 29 Dec | `free_first` as a switch, off by default (from 0.3.3) | 17 of 20 unseen tasks were accepted on the ladder. Measured on 30 December: the choice by itself missed 3 of 13 tasks, the work none of 10 | Making it the default at once |

A unit is one new token of input. Cached input counts 0.1, output 5.

## 14. Parked

| What | State | Why |
|---|---|---|
| **Cloud** (Azure) | Designed on 26 December, nothing created. SQLite and all decisions would stay on the Mac. One box without sign-in and network would run tests, another would hold the sign-in of Codex | The owner put the product first. Also open: the isolation gate, prices, and whether a free plan lets a program use Codex. Fixed for later: a yes for the exact list of files, at most $25 a month |
| **Tree for programs** (the K-tree; K is the number of workers below a lead) | Built. `auto` uses it only for texts. The person can choose it | Worse for programs: 51% of the hidden checks against 86% for new ones, 82% against 93% for changes. For texts as good, for about 57% less |
| **Teams of small workers under a manager** | Experiments only | Mostly a tie or a loss. A strong free model passed 135 of 138 hidden checks alone and with a manager. A weak one rose from 0 to between 1 and 14 of 30, which is of no use. A local model wrote two whole programs nearly right (33 of 35 checks), but only with a design that was twice as long as the program |
| **Several people** | Not begun | Each needs an AgentOS, a database and accounts of their own. The vendors do not allow one sign-in for others |

## 15. Known weak points

These are the places where we expect justified criticism.

1. **Words decide about privacy.** In a `PUBLIC` project the protection is a guess, in the other classes it is a rule. A better design for "who may read this file" failed its own test as a draft and is not built.
2. **The way with the best result for its cost is not the default.** The ladder did 17 of 20 unseen tasks without senior credit, and `auto` still takes a senior. The two have not been compared on the same unseen tasks.
3. **Dependence on one provider.** All strong free models are Google's, with about 20 requests a day for each.
4. **Trust has only three levels:** this Mac, an account, a free plan. How a vendor handles data does not count.
5. **An MCP client counts as an account of the person.** It gets nothing of a `SECRET` project, but can read a `CONFIDENTIAL` one and pass it on. Up to 0.3.2 it can also pass off its own words as the person's, and any agent can do that in one way ([state and evidence](STATUS.md#5-known-faults-and-open-points), point 8). From 0.3.3 a job cannot have a role of AgentOS or stand directly below a request (`create_delegated_task`). Whoever needs the person's words goes up to a step or to the request (`asked_in` in `services/earlier.py`, `top_of` in `core/photo_notes.py`). A change can only be submitted for the task that its folder belongs to.
6. **Settings belong to the place of a folder.** A copy of a `SECRET` project in another place is a new project, so `INTERNAL`.
7. **Size.** Three files have about 4,000 to 7,000 lines, and several word lists for "private" have to be kept alike.
8. **Code that only tests call:** `services/task_dispatch_service.py` with the run loop of `core/dag_scheduler.py`, `deliver` in `services/message_service.py`, `run_dag` in `workforce/parallel.py`, and `verification/`. Whoever connects it again has to add the data policy and the yes for a senior.
9. **Thin evidence.** Mostly Python projects, no version ran every task twice, and nobody but the owner has used it.
