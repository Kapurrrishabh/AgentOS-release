# User guide

This guide explains how to install AgentOS, use it every day, and get out of trouble. It is for the owner and for testers who have never seen it and are no experts.

31 December 2026, for version 0.3.4. **This is a test version, not ready for production.** Only the project's own review has accepted it, and no outside reviewer. What was measured and what is open: [status](STATUS.md).

**Contents**

1. [What AgentOS does](#1-what-agentos-does)
2. [Install and first start](#2-install-and-first-start)
3. [Connect agents and models](#3-connect-agents-and-models)
4. [Everyday use](#4-everyday-use)
5. [Who does the work](#5-who-does-the-work)
6. [Privacy](#6-privacy)
7. [Permissions and confirmations](#7-permissions-and-confirmations)
8. [Checks, undo, costs and limits](#8-checks-undo-costs-and-limits)
9. [Automation](#9-automation)
10. [Back up, update, uninstall](#10-back-up-update-uninstall)
11. [Troubleshooting](#11-troubleshooting)
12. [All commands](#all-commands) and [all settings](#all-settings)

## 1. What AgentOS does

You say in your own words what should change in a project. A free AI model or a coding agent of yours does it in a separate copy. AgentOS runs your tests, shows you the change, and takes it over only if you say so. It runs in the terminal of your Mac and never uses a paid API.

| Word | Meaning |
|---|---|
| Senior | A coding agent with your own account: Codex, Copilot or Antigravity. Its credit is limited |
| Free model | A model on the free plan of a provider such as Google or Groq, or a small one on your Mac |
| API model at senior level | A strong free model that you have allowed to do larger work |
| Change (or proposal) | The finished work, waiting for your decision |
| Merge | Take the change over into your own branch. AgentOS never pushes to the internet |
| Check | A test or another command that shows whether a change works |

### What happens to a request

1. **AgentOS looks at the request** and chooses who does it. It says why, and what it will about cost.
2. **You answer what only you can answer:** who may read the project, whether a senior may use its credit, which files may change.
3. **Somebody does the work** in a separate copy. Your own files stay as they are.
4. **The checks run,** after your yes to each command.
5. **You see the change** and decide: merge it, have it reviewed, say what should be different, or leave it for later.

| Who | Decides | Never decides |
|---|---|---|
| You | Who may read the project, whether a senior starts, which files may change, which commands run, whether a change is merged | |
| AgentOS | Which model or agent is asked, and in which order | A merge, more rights, or a yes for you |
| Seniors and free models | How they do their part, inside the files you named | Which files they get, and whether the result is merged |

### What to expect

- **Small and medium tasks under your eyes work best.** In the last measurement (28 December 2026, version 0.3.0) free models finished 17 of 20 unseen tasks without a senior, most of them in 1 to 6 minutes. The first 16 all succeeded. Then the free requests of the day ran out or the models were overloaded. The three failures delivered nothing. Later versions have not been measured with new tasks.
- **One free Google key is enough for about 15 tasks a day.**
- **Handing work out does not save credit in general.** In 16 tasks on 26 December, a senior with free helpers did worse than Codex alone and used 22% more credit. So one senior alone is the usual way.
- AgentOS cannot use other apps, sign in on web pages, or judge videos, PDF files and slides by looking at them.

## 2. Install and first start

**You need** a Mac with Apple silicon, macOS with Git, Python 3.13 (3.12 and 3.14 are accepted, but the tests run on 3.13), and about 2 GB of free disk space. You also need a coding agent or a free Google key. For the first try, take a small project or a copy of one.

**With one line** (from the first published version on): copy the line that begins with `curl` from the page of the release into Terminal. It downloads one package, takes it only if its checksum is right, and installs it. The package stays in `~/.agentos/package`; the scripts named below lie there in the folder `scripts`.

**From a folder with AgentOS:** open Terminal, go to that folder, and look first at what would happen:

```bash
bash scripts/install.sh --plan
```

```bash
bash scripts/install.sh
```

The installer needs no administrator. It puts the program into `~/.agentos`, makes the command `agentos`, and prepares the database. If Python is missing, it says how to get it. `--basic` leaves out the packages for Codex, Groq and Gemini. Then type `agentos doctor`. It changes nothing, and if it names a problem, it also says what helps.

### Linux and Windows

*From version 0.3.5. What was tried there and what was not stands in the [status](STATUS.md).*

**On Windows, AgentOS runs in WSL 2.** That is the Linux that Microsoft offers as a part of Windows 10 and 11. A program made only for Windows would lack the closed rooms that hold agents and tests back, so there is none. You type `agentos` in the folder of your project on a drive of this computer, and do not need to know Linux. Copy the line that begins with `irm` from the page of the release into PowerShell. The installer looks first and changes nothing before you say yes. If Ubuntu is missing, it stops and names the steps: open PowerShell as administrator, type `wsl --install -d Ubuntu-24.04`, restart if Windows asks for it, choose a name and a password for Linux, and use the one line again. With `$env:AGENTOS_PLAN = 1;` in front of the line it only shows what it would do. It needs Windows 10 (22H2) or Windows 11.

**On Linux** (x86_64 or aarch64) you need Python 3.12 or later with `venv`, Git and `bubblewrap`. Ubuntu 24.04 and Debian 13 have them. Ubuntu 22.04 and Debian 12 need a newer Python, named with `--python`; Alpine does not work.

```bash
sudo apt install python3-venv bubblewrap git curl unzip
```

Then the line that begins with `curl`, as on a Mac. Ubuntu outside of Windows does not let `bubblewrap` work at first. The installer then prints the three lines that allow it.

**What is different there:**

| | On Linux and Windows |
|---|---|
| Closed rooms | Made by `bubblewrap`, with nearly the same limits. A new file that editors or agents obey, such as `.vscode`, is not refused but taken away when the program has ended. Tests reach only servers that they start themselves, so no database beside them |
| Your name for Git | A new Ubuntu does not know it, and Git then saves nothing. AgentOS says so and names two lines, which you can type in PowerShell too |
| Your keys | On Windows, Windows itself protects them for your account (DPAPI). On Linux they lie in the key store of the desktop, GNOME Keyring or KWallet. Without one, AgentOS saves no key |
| Your data | `~/.local/share/AgentOS`, on Windows inside of WSL |
| Copilot and Antigravity | Not yet. Nobody has tried them there. Codex, Gemini and all free models can be connected |
| Sorting files, opening pages in a browser | Not yet |
| Photos | Only PNG and JPEG up to 2.8 MB |

**Programs of Windows,** such as its Git or Node, are not used: they would run outside of the closed rooms. What a project needs has to be installed in Ubuntu, also pytest (`sudo apt install python3-pytest`). If AgentOS does not find a program that you did install there, such as Node from nvm, open Ubuntu, go to the project and type `agentos` there.

**Remove it from Windows:** `$env:AGENTOS_UNINSTALL = 1;` in front of the same line takes away the command `agentos` of Windows. AgentOS and your data stay in Ubuntu; there, see [Uninstall](#10-back-up-update-uninstall).

**Projects on the disk of Windows** (`C:\`) work, but slowly, because each file goes through a bridge. A project in the home folder of WSL is much faster. Git for Windows writes other line ends into the files, and Git in WSL then takes them for changed. The terminal of AgentOS says so before it begins, `agentos doctor` too, and both name the command that helps: `git config core.autocrlf true`, once in the project. Files with such line ends keep them.

### The first change

The shortest way needs one free key from [Google AI Studio](https://aistudio.google.com/apikey). Type these commands one by one, because each asks you something. The [next chapter](#3-connect-agents-and-models) explains them.

1. `agentos connect gemini`
2. `agentos models allow gemini gemini-4-helium --senior`
3. `agentos models allow gemini gemini-4-hydrogen --senior`
4. `agentos models allow gemini gemini-3.6-flash --senior`
5. `agentos policy set --whole-task-tokens 100000 --senior-daily-tokens 2000000`

Then go to the folder of your project, type `agentos`, and in it `/strategy ladder`. That means: a free model does the whole task, and a senior only comes after your yes. Now say what you want, with everything that matters to you:

> Add a function that exports the list as CSV, with a header and tests. Leave the other functions as they are.

AgentOS asks who may read this project. The free model can only work if you answer that it may. **Say no for anything confidential:** on a free plan, people at the provider may read what is sent.

**A folder without Git.** Git keeps the history of a project, so that you can see and undo every change. If there is none, AgentOS offers to start one. It stays on your Mac.

**For testers.** After each task, tell us what you wanted, whether you took the result, how long it took, and what annoyed you. If AgentOS itself fails, add the output of `agentos --version`, `agentos doctor` and `agentos logs --limit 30`. **Read it before you send it:** names of files and words of your requests can be in there.

## 3. Connect agents and models

You need only one of the two kinds below. `agentos setup` shows at any time what is there.

### Seniors: your coding agents

| Agent | Program | Sign in with | Can change files |
|---|---|---|---|
| Google Antigravity | `agy` | `agy login` | Yes |
| GitHub Copilot CLI | `copilot` | `copilot login` | Yes |
| OpenAI Codex | `codex` | `codex login` | Not by itself: it only reads, and AgentOS puts its exact edits into the copy |

AgentOS uses each program's own sign-in and never copies it. `agentos providers doctor` checks the sign-ins; for Copilot that sends one request on your account.

### Strong free models for whole tasks

These six models of Google have done whole tasks alone in tests. The best comes first: `gemini-4-helium`, `gemini-4-hydrogen`, `gemini-3.6-flash`, `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.5-flash`.

- **The key** that `agentos connect gemini` asks for is not shown, and is kept in the Keychain of your Mac. Never put a key into a chat or a file.
- **`--senior`** means that the model may also plan, review and change the files you name.
- **`--whole-task-tokens`** says how large one request may be. The usual 32,000 are too few for a larger program. `--senior-daily-tokens` is what one such model may use in 24 hours.

**Allow several.** Each has a limit of its own, about 20 requests a day, and refused requests very likely count too. The best ones are often overloaded; then the next one that you have allowed does the task.

### Free models for small jobs, such as reading or drafting one part

| Provider | Good to know |
|---|---|
| Groq, Cloudflare | Also the only ones that may get a picture |
| Gemini | Of the six models above, only `gemini-3.8-flash` also does small jobs. The others are kept for whole tasks |
| OpenRouter, SambaNova | On OpenRouter only models listed at a price of zero |
| NVIDIA NIM | Cannot be used yet, because it does not say how much text its models accept |
| Ollama, on your Mac | No daily limit, and nothing leaves the Mac. On 8 GB only small models fit |

For example Groq: type `agentos connect groq`, then `agentos models discover`, then `agentos models allow groq`. AgentOS cannot see what a provider would charge, so every model on the internet is blocked until you allow it. Look up which models of the list your free plan includes, and type their numbers. **Allow models only if the account has no payment method.** An approval holds for 30 days. It ends earlier if you change the key, or if the provider reports a cost or asks for a payment method. `--withdraw` ends it by hand. In the terminal the same is `/connect` and `/allow`.

**Ollama.** AgentOS never downloads a model. Install Ollama, type `ollama pull gemma3:1b`, then `agentos models discover`. AgentOS loads one local model of up to 1.5 GB, and only while 3 GB of memory is free. Expect little of it: in a test, `gemma3:1b` got none of 12 small functions right. For a larger model see `AGENTOS_LOCAL_MODEL` and `AGENTOS_LOCAL_MODEL_GB` in [all settings](#all-settings).

### Web search and other programs

**Search:** connect `tavily`, `brave_search` or `exa`, then allow it: `agentos models allow-search tavily`. The search gets only the question you typed.

**AgentOS as a tool of another program (MCP):** `agentos mcp issue antigravity` gives access to this project for 30 days, and `agentos mcp config antigravity` prints the settings to add there. They hold a reference and no secret. `agentos mcp revoke antigravity` ends it.

## 4. Everyday use

### One change, from start to finish

**Say what you want** and press Enter. `@` helps you name a file:

```
> Add a subtraction function to @src/calc.py with tests
```

AgentOS lists the steps and shows who does what. Ctrl+C stops it; `/resume <task>` goes on from there.

**Say yes to a senior, if one is needed.** AgentOS names the agent and what the request will about cost. The yes counts for this agent and this request, with its corrections and reviews. If another agent has to take over, you are asked again.

**Decide about the plan.** Larger work can have a plan, which you see before anything is built on it. You can begin, say what should be different, or stop. A new plan costs one more turn of a senior. In `AUTO_EDIT` mode the work goes on by itself after 10 seconds; any key stops that. Put `"plan": "ask"` into `.agentos.json` of a project to be asked there every time.

**Say which files may change.** AgentOS suggests files and folders. Edit the list or press Enter. Changes outside of it are refused and never saved.

**Decide about the change.** You see it with line numbers, and one question:

```
No checks are set up. What should happen with this change?
   1. Merge it into main without passed checks
 ❯ 2. Have another agent review it first
   3. Say what should be different
   4. Decide later
```

Use the arrow keys and Enter, or type the number. A single key never merges, and keys that you press before a question appears do not answer it. A change that you leave for later waits under `/diff`.

If a senior says that something is missing, the question names it and offers "Have it finished". If a review finds something after the merge, AgentOS offers to have it corrected.

### Not only code

Any task works that ends in files: a post, a report from a table, a small website, a cut video. Start in the folder with your material.

```
> Write a post based on brand.md for students, at most 80 words, and end with a question.
> Analyse sales.csv. Write report.md with the revenue per month and make a chart as chart.png.
> Make it shorter.
```

- **Put facts into a file** such as `brand.md`. Free models may only claim what stands there or in your request.
- **Limits you name are measured:** words, speaking time, columns, length and size of a video. Limits for a part, such as "each at most 40 words", are not; AgentOS then says so.
- **Programs:** a chart or a video needs a small program. A model writes it, and you are asked before each version runs. It runs without a network and cannot read your other files.
- "Make it shorter" is taken to be about what was merged last.

### Keys and typing ahead

| Key | What it does |
|---|---|
| `/` | Commands. The first letters are enough if only one command begins with them |
| `@` | Name a file. Files that usually hold secrets are not offered |
| Shift+Tab | Change what agents may do, for this window only |
| Alt+Enter (in Windows Terminal: Esc, then Enter) | New line |
| Up, Ctrl+R | Earlier input, and search in it |
| Ctrl+C | Stop a run or discard input. Twice leaves AgentOS |
| `?` | Show these keys |

You can type while somebody works. If an agent is at work on your files or a plan, it gets your words after its answer. If not, they become the next request. After Ctrl+C or a failure nothing begins by itself: your text waits in the input box.

If AgentOS recognises a key or password in what you type, it leaves it out before anything is saved, and tells you.

### See and steer

| You want to | Type |
|---|---|
| See where everything stands, and why a step waits | `/status` |
| Know who did what, why, and what it cost | `/why`, or `/why <task> --full` |
| Try a failed step again | `/resume <task>` |
| Have the plan another way | `/replan <what should be different>` |
| Choose the agent yourself | `/run copilot` |
| Get the answer of a senior instead of a free model's | `/run --senior <task>` |
| Choose the kind of work, if AgentOS guessed wrong | `/plan --workflow bug_investigation_repair <objective>`. `/workflow` lists them |
| Work in another project | `/projects <number or name>` |

IDs can be shortened to their first eight characters. By hand, a decision is `/diff <id>`, then `/approve <id>` and `/apply <id> --allow-protected`, or `/deny <id> <what is wrong>` and `/resume <task>`. `--allow-protected` is needed for `main`, `master` and your default branch. Without passed checks, `/approve` also needs `--accept-unverified`.

**Several windows.** Usually one senior works at a time, and a second window waits up to 15 minutes. With `AGENTOS_CODING_AGENTS=3` up to three can work, best in different projects; each further one needs 1 GB of free memory. A file belongs to one step at a time, whatever the window.

### Research

Name up to three pages in your question and AgentOS reads them. A page that shows nothing without its scripts is opened in an invisible browser, if Chrome, Brave, Edge or Chromium is installed. It cannot sign in, send a form or download. To switch it off: `agentos policy set --no-open-pages`.

### Sort your own files

```bash
agentos files sort ~/Downloads --by month
agentos files aside ~/Downloads --only "*.dmg" --days 90
agentos files undo
```

You always see the whole list first, and nothing moves before your yes, in every mode. No file is replaced or deleted: `aside` puts files into a folder "To delete" that you empty yourself. No model takes part. AgentOS refuses your home folder itself, Library, whole disks, Git projects and folders of programs.

### Teach it how you work

These texts give no model more rights, open no private file, and skip no check.

| What | Where it lies | How to use it |
|---|---|---|
| **Rules of a project** | `AGENTS.md`, or else `CLAUDE.md`, in the project | AgentOS shows you the text and asks once for each version, because a cloned project can bring rules of a stranger. `/rules`, `agentos rules allow`, `agentos rules refuse` |
| **Skills:** how one kind of work is done | A folder with a `SKILL.md`: at the top `name` and `description`, below it the text | `agentos skills add <folder>`, then `/skill <name> <what you want done>`. Skills that a project brings along need your yes |
| **Profiles:** your words for one role | A file in the folder that `agentos profiles list` names, with `name`, `for` (plan, make or review) and `prefer` | `agentos profiles use <name>`, `agentos profiles off` |
| **Own workflows:** steps that you repeat | A small TOML or JSON file | `agentos workflow new <name>` shows an example. Then `agentos workflow run <name> "<wish>"` |
| **Lessons:** what was corrected once | Kept by AgentOS, for each project | `agentos memory lessons`, with `--add` or `--remove`. At most five go with a job. Nothing is learned from security work |

Antigravity opens `AGENTS.md` by itself. Before your yes it is told not to follow it, but it cannot be kept from reading it.

### What AgentOS remembers

AgentOS keeps notes on each project: what is done, open steps, found problems, decisions. They lie in the app data, not in your project. `agentos memory show` prints the index, and `/context` shows what the last step was told.

## 5. Who does the work

### The ways of working

| Way | Who does it | When AgentOS takes it by itself |
|---|---|---|
| `senior` | One senior, from beginning to end | The rule. Always for access, secrets and personal data |
| `tree` | A senior plans, up to three free models write at the same time, the senior judges | Only where it was as good and clearly cheaper in measured runs. Today: texts |
| `hybrid` | A senior plans and writes the code, free models draft the rest | Never: nobody has measured it |
| `ladder` | One strong free model does the whole task. A senior comes only if that fails and you say yes | Only with `free_first`, see below (from 0.3.3) |

To choose yourself: `/strategy senior` for this window, `agentos run "..." --strategy ladder` for one request, `agentos config set strategy ladder` for a project, the setting `AGENTOS_STRATEGY` for all. What you have fixed is never changed by AgentOS, with one exception: on the ladder, work that touches access, secrets or personal data goes to a senior, after your yes. A request that has begun stays as it is.

### The ladder

1. One strong free model gets your request and the files of the project in one message, and answers with all files. The first time in a project you see the list of files and say yes or no. A no is kept until you name the model yourself.
2. The tests run in the separate copy, after your yes. If they fail, the model gets the output once and repairs.
3. If a model is overloaded or used up, the next one that you have allowed takes over. If all are busy and one is free again within two minutes, AgentOS waits once.
4. If it is still not solved, the files are put aside outside of your project, and you choose: a fresh try, waiting, a senior for about so many units of credit, or stop. The senior starts afresh and does not see the failed work.

A model gives at most three answers for a task. For a small task `gemini-3.6-flash` goes first, so that the best model is there for a large one. Before the work begins, you see how many free requests are left today, as far as AgentOS can count them.

**No senior reads such a change, so read it yourself before you merge.** If only older tests fail that the model did not touch, you get the work together with that warning.

### Free first, a trial (from 0.3.3)

AgentOS can take the ladder by itself, if you allow that for a project. It is off at first. Type `agentos config set data_class PUBLIC`, then `agentos config set free_first on`. Then a strong free model begins with new programs and with changes of a program. It does not if the project is not `PUBLIC`, or if the free requests of the day are nearly used up. AgentOS says which. If the request sounds like a security hole, access or personal data, a senior does it; from 0.3.4 AgentOS asks you first, because many such requests are harmless.

> **Before you report a security hole, type `/strategy senior`.** AgentOS recognises such requests by their words, and misses many plain sentences, such as "Currently members can see the loans of others".

**A text, or the program?** (from 0.3.4) "I need a list of the open orders" can mean a file that is written once, or something that your program is to print. Where AgentOS cannot tell, it asks "What should come out of it?".

To end it: `agentos config set free_first off`. Before you go back to version 0.3.2 or older, type `agentos config unset free_first`. Older versions cannot read that setting and then treat the project as `SECRET`.

### A senior only after your yes

AgentOS asks before Codex, Copilot or Antigravity works on a request. To name one, as in `/run codex`, is a yes to that one. Without a terminal nobody can say yes, so none starts by itself. To switch the question off: `AGENTOS_ASK_BEFORE_SENIOR=false`.

With `senior`, often nobody else reads an ordinary change. A second senior is proposed by itself only for access, secrets, personal data, and code that passes data from outside on, for example into a web page or a database query. Have something important reviewed before you merge it.

If a request has used clearly more credit than one senior alone would need, AgentOS stops correcting and asks you. This works for Codex only, because no other agent says what a turn has cost.

### When somebody cannot work

- **A senior** without quota or sign-in passes its step on, with the files as they are. `/agents` shows what is known about each quota. "Not known" does not mean empty.
- **A free provider** that fails gets a pause, and another one is asked. `agentos providers status` shows who rests, why and until when.
- **A weak answer** goes to another model, then to a senior. AgentOS cannot check that an explanation is right.
- **To switch one off** in all windows: `/agents off copilot`. `/agents on copilot` brings it back.

## 6. Privacy

### Who may read a project

AgentOS asks once for each project, as soon as you have allowed a free model. Until then no free model on the internet gets anything of it.

| Class | Models on this Mac | Codex, Copilot, Antigravity | Free models on the internet | Web search |
|---|---|---|---|---|
| `PUBLIC` | yes | yes | yes | yes |
| `INTERNAL` (also without an answer) | yes | yes | only one that you allow, for that request | no |
| `CONFIDENTIAL` | yes | yes | no | no |
| `SECRET` | yes | no | no | no |

**The class is what protects you.** Choose `PUBLIC` only where nothing is confidential. The question in the terminal offers only `PUBLIC` and `INTERNAL`. For the other two type `agentos config set data_class CONFIDENTIAL` or `SECRET`. If AgentOS cannot read the settings of a project, it treats it as `SECRET`.

### What leaves your Mac

| To whom | What |
|---|---|
| Codex, Copilot, Antigravity | Your request, and any file in the copy of the project that they open. Only `SECRET` stops that |
| A strong free model on the ladder | Your request, the files of the project, the names of files that are too large, and what the tests print. Files that sound private or hold a key stay here |
| A free model with a small job | The job and the parts of files that it needs. It may look up at most three more things in the project |
| A web search | The question you typed |
| Nobody | Your keys, the database of AgentOS, and the names of files that you sort with `agentos files` |

`LOCAL_ONLY` (`agentos config set routing_mode LOCAL_ONLY`) keeps free models and API models on this Mac. **Codex, Copilot and Antigravity still send what they read to their own services,** and an allowed web search still gets your question. To stop everything, use `SECRET`. From 0.3.4 both hold at once, also for a step that is running: what has been sent is gone, and nothing more follows. The same goes for a model that you block again (`agentos models allow <provider> --withdraw`) and for a step or a whole request that you cancel (`/cancel <id>`). If you say "No" when AgentOS asks whether a model may have the files of this project, that model gets nothing of it, whatever the work is. If you say "No" when it asks whether a model may work on one request, no free model on the internet gets anything of that request, also if you plan it anew: then AgentOS asks "Who should do it?". Later requests do not tell free models of it. In both cases `/run <model>` asks you again. Ctrl+C is no answer. AgentOS knows the request by its words: with a few words more it is a new one, so say "No" again, or mark the project `CONFIDENTIAL`. In 0.3.2 and 0.3.3 that "No" held on the ladder only. In older versions stop the step first with Ctrl+C. `/mode free_only` lets small jobs of one window go out against a general `LOCAL_ONLY`, until you save the general settings again. It never overrules the setting of a project.

### Requests that sound private

In a `PUBLIC` project, a request that sounds like a security hole, access, health, money or other people's data is kept away from free models, and so is every step that can get its result. On the ladder, and from 0.3.4 also with `free_first`, AgentOS shows you the whole request and asks who should do it. A long one is shown page by page (from 0.3.4). One of more than 10,000 characters or 240 rows, and one that is typed where nobody can answer, goes to a senior without that question. Choose a free model only if nothing in it is confidential and it does not report a hole. The answer counts for this request only. "A senior" holds for all of it (from 0.3.4): no free model on the internet gets anything of it, also not what you add later, unless you say yes afterwards to one model (`/run <model>`) or to the photos of it. If you use the request again, or a sentence of it that had made AgentOS careful, it asks you once more, so you can take your answer back: `/plan --new` and the request. To go back from "Free models" to a senior: `/strategy senior`, then the same.

**If you change your mind between the plan and `/run`,** the last word counts from 0.3.4: mark the project for fewer readers, or answer "A senior" for the same request in another window, and the free model does not get it. That holds for photos, too. If you have closed AgentOS after "Free models", it does not go on by itself with such a request in the new window: type `/plan --new` and the request, and answer again. In 0.3.2 and 0.3.3 plan the request anew after a change of mind: `/plan --new` and the request, not `/replan`, which takes a yes to photos along.

What you report as a hole, in a request or while you send a change back, is also compared with every later message to a free model. Six words in a row are enough to stop it.

**AgentOS compares words and understands no meaning.** So know the limits:

- It misses many plain sentences: in a test with 160 requests about half of the security holes and personal data went to a free model without a question. For a report of a security hole, type `/strategy senior` first.
- In version 0.3.2, a label in front hides a hole: "Problem: Members can see ...". Leave the label out. From 0.3.3 labels are seen through.
- If a senior retells your report in words of its own, or if it stands in a picture, no rule notices that.
- In a request for a text, or if you choose the kind of work with `/plan --workflow`, small jobs may say what the request says. From 0.3.4 not if you have answered "A senior".
- It also stops harmless requests, such as "guests may bring somebody". That costs a question or senior credit, and no privacy.

For a project where nothing may slip through, the class is `CONFIDENTIAL`.

### Private files

Free models never get files that usually hold keys, such as `.env`. They also do not get a file whose name sounds private (salaries, contracts, customers, diary, in English and German) unless your request names it, and nothing that repeats what stands in such a file.

For tables and other data files, naming the file is a yes: "Analyse sales.csv". A clear no keeps it here: "Do not use orders.csv", "orders.csv is confidential". **Say it plainly.** Hints such as "orders.csv is none of your business" are not understood, and then the file counts as named. If AgentOS took a yes for a no, end your request with "Use orders.csv."

This is about free models and API models. Seniors can open these files. A key inside an ordinary file is removed if AgentOS recognises it, so keep passwords out of files that Git tracks.

### Pictures and photos

Only models at Groq or Cloudflare that you allowed, and that passed a small test, ever get a picture. In `ASK` mode you are asked for each task. For your own photos you are asked in every mode; they are made smaller, and place, time and device are taken out. The question names the providers that see the photos and those that are told what is in them. From 0.3.4 nobody else gets either, and if you say "No" later, no free model hears any more of it. To switch it off: `agentos policy set --no-show-pictures`.

### Settings for one project

| Setting | What it does |
|---|---|
| `data_class`, `routing_mode` | Who may read the project, see above |
| `permission_mode` | What agents may do here, see [the modes](#the-four-modes) |
| `strategy`, `free_first` | Who does the work. `free_first` is new (from 0.3.3) |
| `preferred_seniors` | Who is asked first, for example `codex,copilot` |
| `seniors_only_review` | `off`: Codex dictates its corrections again, instead of leaving them to free models |

`agentos config show` lists them, `set` and `unset` change them. In the terminal it is `/config`. They lie in the app data, never in the project, because a project can come from somebody else. **If you move a folder,** type `agentos projects relink <id> <new folder>`. Otherwise it counts as a new project without these settings.

## 7. Permissions and confirmations

### The four modes

| Mode | Reading | Changing the files you named | Running commands |
|---|---|---|---|
| `READ_ONLY` | yes | no | no |
| `PLAN` | yes | no | no |
| `ASK` (usual) | yes | after your yes | after your yes |
| `AUTO_EDIT` | yes | yes | after your yes |

Change it with `/permission <mode>`, or with Shift+Tab for this window. AgentOS asks before it keeps a setting that allows more. A project can be stricter at any time. Without a terminal, every question counts as no.

**In no mode** does AgentOS merge without you, change files that you did not name, use a paid API, move your own files without asking, run Git hooks of a project, or let an agent answer for you. An approval of a change covers exactly that change, lasts 24 hours, and is looked at again right before the merge. Files that other programs obey, such as `.vscode`, `.claude`, `.github/workflows` or `AGENTS.md`, change only if you name them.

### What is closed in, and what is not

macOS has a sandbox: a closed room for a program, which cannot reach other files or the network.

| What runs | Where |
|---|---|
| Copilot and Antigravity, with the commands they start | In the sandbox. They read macOS, their own program and settings, and the copy of the project. They write in the copy and in their own records, and reach only the internet addresses of their vendor |
| Codex | In its own closed mode. It reads only the copy and developer tools, and changes nothing |
| Your checks | In the sandbox: no internet, no other files. On a Mac they may reach servers on it, elsewhere only those that they start themselves |
| Programs that a model wrote to make a result | In the sandbox, without a network |
| **A check that you let out, or all checks after `--no-sandbox-checks`** | **No sandbox: all your rights, files and keys** |
| **A hook with `--own-rights`, or one added before version 0.3.0** | **No sandbox: all your rights** |
| **What you start yourself after a merge** | **No sandbox. Read a change before you run it** |

This has limits. The sandbox protects your other files, not the content of the copy: that goes to the vendor of the agent. Copilot and Antigravity need the Keychain for their sign-in, and macOS cannot limit that to one entry. Antigravity can also reach most ports of this Mac. Your yes to a check is a yes to the command line, not to all that the script behind it does. If macOS offers no sandbox, Copilot, Antigravity, checks and closed-in hooks do not start. On Linux and Windows `bubblewrap` makes the closed rooms, see [Linux and Windows](#linux-and-windows).

### Answers that count for later

If an agent asks for a command that only shows something, such as `cat src/calc.py`, you can also answer "always" for this project. For any single command you can answer "never". Such an answer holds for 90 days. "Always" is not offered for anything else, also not for tests and scripts, because the agent writes what those run. `/permissions` lists the answers and removes them.

### Who allowed what

`agentos audit` tells in plain words what agents wanted, what was refused, and what you decided. Useful options are `--kind refused`, `--since 2h` and `--task <id>`.

AgentOS refuses to approve, merge, undo, change settings or allow a model if the command comes from an agent or a check that it started. That is a hurdle and no wall, so read what you allow.

## 8. Checks, undo, costs and limits

### Set up checks

AgentOS runs your tests before you decide. It recognises pytest, unittest, `npm test`, `make test`, `cargo test`, `go test`, and a `build` in `package.json` or a Makefile. `agentos checks setup` shows what it found and saves it after your yes, in `.agentos.json` in the project:

```json
{
  "verification": {
    "tests": "python3 -m unittest discover -s tests",
    "build": {"command": "npm run build", "timeout_seconds": 1200, "working_dir": "web"}
  }
}
```

The other names are `lint`, `typecheck`, `security`, `format`, `integration_tests` and `custom`. A check may take 300 seconds, or up to 1,800 if you say so. Programs are looked up in the standard folders only. For a tool in your project's own environment, write its whole path, beginning with `/Users`.

Each command needs your yes. It holds for 15 minutes, for exactly this command and this copy.

**If a check cannot work in the sandbox,** for example because it needs the internet, a terminal of its own, or your Git settings, let that one out: `agentos checks outside tests`. It then runs with all your rights, and AgentOS asks before each new version. `agentos checks inside tests` closes it in again. `npm ci` and `npm install` may reach the public index of npm; what a package wants to run while it is installed does not run.

### What was checked, and what was not

Below each change you see what is known about it, and `/quality <id>` lists every point.

| Word | Meaning |
|---|---|
| confirmed | AgentOS measured it, or one of your files says it in the same words |
| a free model agrees | It said yes, but nothing proves it. Look yourself if it matters |
| without proof | A model said yes and named no line that fits |
| wrong | It speaks against your facts, your request or a condition |
| open | Nobody has looked. That never counts as right |

**Confirmed is not certain.** Read what matters to you yourself. AgentOS also names new packages, and programs that would run by themselves.

### Take a change back

```
/undo            the change that was merged last
/undo 3fa9c1d2   this one
```

AgentOS shows what would change and asks. Then it makes a new commit that takes the change out; nothing is rewritten or pushed. The same command with the same ID brings it back. The files of this change must have no open edits. If something was changed later in the same place, AgentOS changes nothing and says what has to go back first. Files that a program made, such as a chart, stay in your folder.

### What it costs

`/usage` shows the tokens of today and what is known about each senior's quota. `agentos usage` adds the last seven days, and `/why` ends with the cost of one request. Numbers are marked as observed, estimated or unknown. "Units" are senior credit: for Codex, output counts five times, and input it has just seen a tenth. How the other agents count is not known.

### The limits of a day

| Limit | How much | To change it |
|---|---|---|
| Requests to one strong Google model | About 20 a day, set by Google. New ones come at midnight in California | Allow several models |
| One API model at senior level | 200,000 tokens or 200 requests in 24 hours | `agentos policy set --senior-daily-tokens 2000000` (tokens only) |
| One request for a whole task | 32,000 tokens, question and answer together | `agentos policy set --whole-task-tokens 100000` |
| Small jobs of one free provider | 200,000 tokens and 200 requests in 24 hours | `agentos policy set --free-daily-tokens groq=400000 --free-daily-requests groq=1000`. `groq=default` goes back |
| One small job | 8,192 tokens | Fixed |

AgentOS counts only its own requests, not what you use elsewhere with the same key. If a provider says that nothing is left, that counts.

## 9. Automation

### AgentOS in scripts

With `--json` a command prints one JSON object on standard output and never asks anything. Progress goes to standard error. It works for `run`, `status`, `tasks list`, `tasks inspect`, `integration proposals`, `integration verify`, `usage` and `providers status`.

**A script cannot say yes for you.** So prepare three things:

| What stops a script | What to do before |
|---|---|
| In `ASK` mode an agent may not change files: `CONFIRMATION_DENIED` | `agentos policy set --permission-mode AUTO_EDIT --confirm`. The change is still not merged |
| No senior starts without a yes: `WAITS_FOR_YOU` | Name one with `--agent`. That is the yes |
| Nobody has allowed the checks: `CHECKS_WAIT_FOR_PERSON` | At a terminal: `agentos integration verify <change>`. Or allow the command there with `agentos verification-approvals approve <approval_id>`; for 15 minutes a script can then run it |

A yes to a check cannot be given in advance for a change that does not exist yet.

| Exit code | Meaning |
|---|---|
| `0` | Done |
| `1` | It failed |
| `2` | Wrong use, or a person is needed |
| `3` | The work is saved and waits for a decision |
| `4` | No agent or model can work now. The same command can succeed later |
| `130` | Stopped with Ctrl+C |

These codes hold with `--json`. Without it, `agentos run` also ends with `0` if a change waits for you.

`ok` is `true` exactly if the exit code is `0`. Otherwise `code` holds a fixed name, such as `WAITS_FOR_DECISION`, and `message` a sentence for people, whose words can change. The answer to `run` holds `request`, `steps`, `change` (with `id`, `files` and `checks`) and `next`, the commands that a person needs now. The same wish again starts nothing twice. Times are in UTC, and what is not known is `null`.

```bash
agentos run "Update the list of dependencies in README.md" --agent copilot --scope README.md --json
```

For another folder, name it right after the program: `agentos --project ~/code/app tasks list --json`.

### Hooks: your own commands at fixed moments

```bash
agentos hooks add after_change -- /opt/homebrew/bin/ruff format src
```

| Moment | When | Can refuse |
|---|---|---|
| `before_change` | Before an agent begins to change files | yes |
| `after_change` | After that, before you see the change. What it formats becomes part of the change | |
| `before_merge` | Before a change is merged | yes |
| `after_merge` | After it was merged | |
| `step_failed` | When a step has failed | |

A hook gets facts as JSON on its standard input: names and IDs, no contents of files. It starts in the copy of the project, without a shell, and may take 60 seconds (`--seconds` allows up to 600). To refuse, it prints the reason and ends with exit code 2.

A hook runs in the sandbox, without the internet. There, any failure of a hook that can refuse counts as a no. One that needs more, such as sending a message, gets all your rights with `--own-rights`. You confirm each hook when you add it, and again when its file has changed: `agentos hooks confirm <id>`.

## 10. Back up, update, uninstall

**Back up.** `agentos db backup` saves the database, the project notes, your workflows and the settings. It does not hold keys, unfinished copies of projects, results, logs or your hooks. Of the settings of a project it holds only what is stricter than usual. `agentos db backups` lists them, and `agentos db restore <name> --confirm` goes back to one, after it has saved what is there now. Close all other windows first.

**Update.** Close all windows of AgentOS. Then install the newer version [in the same way](#2-install-and-first-start): with the line of its release, or with the two lines in the folder with the newer source. The database is backed up first, and the command `agentos` changes last. If something goes wrong before that, you still have the old version. See [what is new](../CHANGELOG.md).

**Go back:** `bash scripts/install.sh --back`, or after the one line `bash ~/.agentos/package/scripts/install.sh --back`. If the older version cannot read the newer database, it asks before it puts the backup from the update back. Tasks since then are missing afterwards.

**Uninstall.** `agentos uninstall --plan` lists everything that AgentOS has put on this Mac, with the command that removes each thing. Remove your keys while AgentOS is still there: `agentos disconnect <provider>`. Then `bash scripts/uninstall.sh --plan` (after the one line: `bash ~/.agentos/package/scripts/uninstall.sh --plan`) shows what would be removed, and the same line without `--plan` removes it. Your data stays in `~/Library/Application Support/AgentOS`. `--data` deletes it too, with changes that are not merged; you have to type that out, and it cannot be undone. Branches named `agentos/...` stay in your projects.

## 11. Troubleshooting

Start with `agentos doctor`. `/why` tells what happened with a request, and `agentos logs` shows the log.

| What you see | Cause | What to do |
|---|---|---|
| `DATABASE_NOT_INITIALIZED` | There is no database yet | `agentos setup` |
| `DATABASE_UPGRADE_REQUIRED` | The database belongs to an older version, or an upgrade was cut off | `agentos db upgrade`. It makes a backup first |
| The database is damaged | For example a full disk | `agentos doctor` names the command with your newest good backup |
| `NO_CODING_AGENT` | No agent that can do this is installed | Install one and sign in, or allow a strong free model |
| `ALL_AGENTS_UNAVAILABLE` | Quota used up, or not signed in | The message says when each can work again. After signing in: `/run <agent>` |
| `WAITS_FOR_YOU` | A senior needs your yes | Name it: `/run codex` |
| `NOT_FOR_A_FREE_MODEL` | The class of the project or the words of the request keep it here | Let a senior do it, or change the class if nothing is confidential |
| All free models are busy | Overload, or the requests of the day are used up | Wait as offered, allow more models, or try after midnight in California |
| Free models are never used | None is allowed, the project is not `PUBLIC`, or Ollama has too little memory | `agentos routing simulate` says why each one was left out |
| `RESOURCES_BUSY` | Another agent is at work, or there is too little memory for one more | Wait, or close the other window |
| `SCOPE_IN_USE` | Another step or a waiting change holds these files | Decide about that change first: `/diff` |
| `MISSING_WRITE_SCOPE` | Nobody has said which files may change | `/run --scope src/,tests/` |
| `OUTSIDE_OWNED_SCOPE` | The agent changed other files, so nothing was saved | Allow them with `/scope <task> <paths>` and `/resume <task>`, or reword the request |
| `CONFIRMATION_DENIED` | A question was answered with no, or nobody was there to answer | Run it at a terminal, or see [automation](#9-automation) |
| `REPOSITORY_NOT_READY` | The folder has no Git history or no branch, or Git does not know your name | The message names the command. For a new folder: `agentos init` |
| `PREFLIGHT_FAILED` | Your own open changes are in the way, or another branch is checked out | Commit or stash them, or change the branch. Then `/apply` again |
| A check reached its time limit | It needs longer | Raise `timeout_seconds` in `.agentos.json`, then `/verify <id>` |
| A check fails although the code is right | The sandbox closes what it needs | See [set up checks](#set-up-checks) |
| "belongs to another project" | The ID is from a different folder | Go to that folder, or use `agentos --project <folder> ...` |
| `DISK_FULL`, or a warning about the disk | Below 2 GB AgentOS warns, below 500 MB it begins nothing | Free some space. `agentos workspaces gc` removes copies of finished tasks and keeps unmerged work |
| A step was interrupted | A window was closed, or the Mac stopped | Open AgentOS again. It names the step, and `/resume <task>` goes on. A merge that was cut off has either finished or not happened |
| The change is wrong | Models make mistakes | Say what is wrong. If it is merged already: `/undo` |

## All commands

<!-- commands:begin -->

Generated by `make docs`; do not edit. Add `--help` to any command for its options.

IDs can be shortened to any unambiguous start, such as the first 8 characters.

### In the terminal

Start it with `agentos`. Anything that does not begin with `/` is an objective.

#### Work

| Command | What it does |
|---|---|
| `/plan [--workflow <id>] [--new] <objective>` | Break an objective into tasks |
| `/run [agent] [task] [--scope src/,tests/] [--senior] [--mock]` | Run the next task: free models first, a senior agent where needed |
| `/skill <name> <what you want done>` | Do something the way a skill describes |
| `/scope <task> <paths>` | Say which files a task may change |
| `/resume <task\|session>` | Continue interrupted work, or correct a change that was not accepted |
| `/pause <task>` | Pause a running task |
| `/cancel <task\|worker>` | Cancel a task or worker |
| `/replan [task] [what should be different]` | Change the plan in words, or plan again after a step failed |
| `/files sort\|rename\|aside\|undo <folder> [--by month] [--only '*.pdf'] [--to 'Trip {n}']` | Sort or rename files in a folder of yours, after you have seen the list |
| `/workflow [id\|description\|save\|discard]` | List or design workflows |

#### Review

| Command | What it does |
|---|---|
| `/diff [proposal]` | Show the changes in a proposal |
| `/verify [proposal]` | Run a proposal's checks again |
| `/quality [proposal]` | Show what was checked, and against what |
| `/approve <proposal\|request> [--accept-unverified] [--yes]` | Approve a proposal |
| `/deny <proposal\|request> [what is wrong]` | Reject a proposal or request |
| `/apply <proposal> [--allow-protected] [--yes]` | Merge an approved proposal |
| `/undo [proposal] [--allow-protected] [--yes]` | Take back a merged change, or bring it back again |

#### Inspect

| Command | What it does |
|---|---|
| `/status` | Show the project overview |
| `/tasks [--all]` | List tasks |
| `/dag` | Show tasks and what they wait for |
| `/why [task] [--full]` | Tell who did what, why, and what it cost |
| `/sessions` | List agent sessions |
| `/team` | Summarize workers |
| `/workers` | List workers |
| `/worker <worker>` | Show one worker |
| `/logs <worker>` | Show a worker's history |
| `/messages` | List messages between sessions |
| `/queue` | Show queued and active model runs |
| `/usage` | Show tokens of today and quotas of the seniors |
| `/cost` | Same as /usage |
| `/context [task]` | Show what the last step was told |
| `/graph` | Show the project graph state |
| `/memory` | Show memory proposals and updates |

#### Settings

| Command | What it does |
|---|---|
| `/rules [allow\|refuse] [file]` | Show the rules of this project (AGENTS.md), and say if models may follow them |
| `/skills [show\|allow\|refuse <name>]` | Show skills, yours and the project's |
| `/connect [provider]` | Connect a provider with your key |
| `/allow <provider> [models] [--senior] [--withdraw]` | Allow models that your free plan covers |
| `/providers` | List providers |
| `/models` | List inference models |
| `/agents [on\|off <name>]` | Show agents, or switch one on or off |
| `/tools` | Summarize available tools |
| `/permission [mode]` | Show or set what agents may do |
| `/mode [mode]` | Show or set model routing |
| `/config [set <name> <value>\|unset <name>]` | Show or change what holds for this project only |
| `/permissions [remove <id>\|deny\|ask\|allow <command>]` | Show or change saved answers to agents in this project |
| `/routing [task]` | Explain model routing |
| `/strategy [auto\|ladder\|senior\|tree\|hybrid]` | Show or set who does the work: one free model first, one senior, or both |
| `/reasoning [profile] [--confirm]` | Show or set reasoning depth |

#### Session

| Command | What it does |
|---|---|
| `/help [command]` | Show this help |
| `/projects [number\|name]` | List projects, or work in another one |
| `/compact` | Save the state of the work to the project memory |
| `/clear` | Clear the screen |
| `/exit` | Leave AgentOS |

### From the shell

| Command | What it does |
|---|---|
| `agentos agents` | List the roles agents can take. |
| `agentos approve` | List or answer requests from agents. |
| `agentos audit` | Show what agents and programs were allowed or refused, and what you decided. |
| `agentos connect` | Interactively connect a provider using hidden input stored in macOS Keychain. |
| `agentos disconnect` | Revoke stored OS Keychain credentials for a provider. |
| `agentos doctor` | Check this installation and say how to fix what is wrong. Changes nothing. |
| `agentos init` | Make a folder ready: a Git history, the checks it has already, and what comes next. |
| `agentos logs` | Show the AgentOS log as JSON lines. |
| `agentos queue` | Show queued and running model requests. |
| `agentos run` | Plan an objective and work on it until it needs your review. |
| `agentos setup` | Prepare AgentOS on this Mac: database, Keychain check, and what is installed. |
| `agentos status` | Count what AgentOS has recorded. |
| `agentos uninstall` | List everything AgentOS has put on this Mac, with the commands that remove it. |

#### agentos checks

The tests and other checks that AgentOS runs on each change

| Command | What it does |
|---|---|
| `agentos checks inside` | Close a check into the sandbox again. |
| `agentos checks outside` | Let one check run outside of the sandbox, with all your rights. You are asked first. |
| `agentos checks setup` | Propose the tests and the build this project has already, and save them after a yes. |

#### agentos config

Settings for this project only

| Command | What it does |
|---|---|
| `agentos config set` | Set something for this project only. Asks you if agents could do more than before. |
| `agentos config show` | Show what holds in this project, and where that comes from. |
| `agentos config unset` | Take a setting of this project away, so that the general one holds again. |

#### agentos context

Token-bounded session bootstrap context inspection

| Command | What it does |
|---|---|
| `agentos context inspect` | Show what the models of a step were really given, message by message. |

#### agentos credentials

Secure OS Keychain credential status (no secrets printed)

| Command | What it does |
|---|---|
| `agentos credentials status` | Display OS Keychain verification status and non-secret credential metadata. |

#### agentos db

Canonical database inspection and explicit legacy import

| Command | What it does |
|---|---|
| `agentos db backup` | Back up the database, the project memory, own workflows and the settings. |
| `agentos db backups` | List the backups, the newest first. |
| `agentos db import` | Explicitly import a legacy SQLite database into AgentOS (backup-first and atomic). |
| `agentos db remove-backups` | Delete old backups for good, after a yes. |
| `agentos db restore` | Go back to a backup. What is there now is backed up first. |
| `agentos db upgrade` | Bring the database to this version's schema, after a verified backup. |

#### agentos files

Sort or rename files in a folder of yours, and bring them back

| Command | What it does |
|---|---|
| `agentos files aside` | Put files into a folder "To delete" that you empty yourself. AgentOS deletes nothing. |
| `agentos files rename` | Give the files of a folder new names. The ending stays. Shows the list and asks first. |
| `agentos files sort` | Put the files of a folder into folders in it. Shows the whole list and asks first. |
| `agentos files undo` | Bring back what the last run has moved or renamed, or finish one that was stopped. |

#### agentos graph

Local LadybugDB project knowledge graph

| Command | What it does |
|---|---|
| `agentos graph index` | Read the project's files into the code graph. Only changed files are read again. |
| `agentos graph query` | Find files, classes and functions by name. |
| `agentos graph rebuild` | Empty the code graph and index everything again. |
| `agentos graph status` | Show what the code graph holds. |

#### agentos hooks

Commands of yours that run at fixed moments in this project

| Command | What it does |
|---|---|
| `agentos hooks add` | Run a command of yours at a fixed moment. You see it and confirm it first. |
| `agentos hooks confirm` | Allow a hook again after the file behind it has changed. |
| `agentos hooks list` | List the hooks of this project, or the moments at which one can run. |
| `agentos hooks remove` | Take a hook away. |

#### agentos inference

Inference provider tests and bounded runs

| Command | What it does |
|---|---|
| `agentos inference run` | Send one prompt to a model and show its answer. Only free models are asked. |
| `agentos inference test` | Check whether a model provider is reachable and accepts your key. |

#### agentos integration

Integration proposals, diffs, and merge approvals

| Command | What it does |
|---|---|
| `agentos integration apply` | Merge an approved proposal into its target branch. Nothing is pushed. |
| `agentos integration approve` | Approve the exact current changes of a proposal. |
| `agentos integration diff` | Show a proposal's changes exactly as they are. |
| `agentos integration inspect` | Show everything known about a proposal. |
| `agentos integration proposals` | List proposals. |
| `agentos integration quality` | Show what was checked about a proposal, against which source, and what nobody looked at. |
| `agentos integration reject` | Reject a proposal. |
| `agentos integration undo` | Take a merged change back with a new commit, or bring it back again. Nothing is pushed. |
| `agentos integration verify` | Run a proposal's checks again, for example after approving a command. |

#### agentos mcp

Local AgentOS MCP server and provider config snippets

| Command | What it does |
|---|---|
| `agentos mcp config` | Print the MCP settings to add to antigravity, codex or copilot. |
| `agentos mcp issue` | Give an MCP client access to this project. The token is kept in your Keychain. |
| `agentos mcp revoke` | End a client's access to this project. |
| `agentos mcp serve` | Run the AgentOS tool server for an MCP client over stdin and stdout. |

#### agentos memory

Persistent local Markdown memory and proposals

| Command | What it does |
|---|---|
| `agentos memory clean` | Delete the texts that AgentOS keeps to send only what changed. Nothing else is lost. |
| `agentos memory decisions` | List the decisions that every worker gets, or withdraw one. |
| `agentos memory findings` | Show what agents and checks found out about files, as far as the files are unchanged. |
| `agentos memory history` | List earlier versions of memory files. |
| `agentos memory inspect` | Show a memory file. |
| `agentos memory lessons` | Show what free models have learned from corrections. Add or remove a rule. |
| `agentos memory merge` | Accept a proposed memory update and add it to the project's memory. |
| `agentos memory proposals` | List suggested additions to the memory that wait for you, or refuse one. |
| `agentos memory propose` | Suggest an addition to the project's memory. `memory merge` accepts it. |
| `agentos memory share` | Keep a copy of the project context in `.agentos/context/` of the project, or stop it. |
| `agentos memory show` | Show a file of the shared project context. |
| `agentos memory status` | Count memory updates that wait for review or for the graph. |
| `agentos memory sync` | Copy accepted memory updates into the code graph. |
| `agentos memory task` | Show what is known about a step: its goal, its state, its files and open issues. |

#### agentos models

Inference model registry and discovery

| Command | What it does |
|---|---|
| `agentos models allow` | Allow hosted models that your free plan covers, one by one, for 30 days. |
| `agentos models allow-search` | Let research steps search the web with a provider's free plan, for 30 days. |
| `agentos models discover` | Find the models your providers offer. Nothing is downloaded. |
| `agentos models inspect` | Show what is known about a model. |
| `agentos models probe` | Test once whether a model supports a capability. |
| `agentos models status` | Count registered models. |

#### agentos permissions

Saved answers to what agents ask in this project

| Command | What it does |
|---|---|
| `agentos permissions add` | Save an answer for a command: never, always ask, or always allow if it only shows files. |
| `agentos permissions list` | List the saved answers of this project, until when they hold and how often they were used. |
| `agentos permissions remove` | Take a saved answer back. Agents then ask you again. |

#### agentos policy

Durable AgentOS security policy inspection and updates

| Command | What it does |
|---|---|
| `agentos policy set` | Atomically update durable AgentOS security policy (immutable Stage 0 gates stay locked). |
| `agentos policy show` | Display the effective durable AgentOS security policy (fail-closed defaults). |

#### agentos profiles

Your own words and preferences for planning, making or reviewing

| Command | What it does |
|---|---|
| `agentos profiles list` | List your profiles, and which one is in use for what. |
| `agentos profiles off` | Use no profile any more. The files stay. |
| `agentos profiles show` | Show a profile. |
| `agentos profiles use` | Use a profile from now on, in every project. |

#### agentos projects

The projects that AgentOS knows, and moved folders

| Command | What it does |
|---|---|
| `agentos projects relink` | Tell AgentOS where a project is after you have moved or renamed its folder. |

#### agentos providers

Provider discovery and usage

| Command | What it does |
|---|---|
| `agentos providers configure` | Guide secure local configuration without printing or accepting secrets in chat. |
| `agentos providers disable` | Switch a provider off. It gets nothing new, and other agents take over its work. |
| `agentos providers discover` | Show where each coding agent is installed and its version. |
| `agentos providers doctor` | Check coding agents, including a live Copilot sign-in check on your account. |
| `agentos providers enable` | Switch a provider on again. |
| `agentos providers inspect` | Inspect health, capabilities, non-secret credentials metadata, and models. |
| `agentos providers list` | List all known coding-agent, inference, and research providers grouped by category. |
| `agentos providers status` | Show the coding agents and the free models: health, use, and who is paused until when. |
| `agentos providers test` | Check providers; --real sends one harmless prompt to a coding agent. |
| `agentos providers usage` | Show what is known about the quota of each coding agent, and since when. |

#### agentos routing

Intelligent model routing and explanations

| Command | What it does |
|---|---|
| `agentos routing explain` | Explain which model was chosen for a task, and why. |
| `agentos routing mode` | Save the routing mode: free_only or local_only. |
| `agentos routing simulate` | Show which model would be chosen, without running anything. |
| `agentos routing status` | Show the routing mode and its limits. |

#### agentos rules

Rules that a project brings along (AGENTS.md), and who follows them

| Command | What it does |
|---|---|
| `agentos rules allow` | Read the rules of this project and let models follow them. Asked again if they change. |
| `agentos rules refuse` | Give the rules of this project to no model. |
| `agentos rules show` | Show the rules of this project, and whether models may follow them. |

#### agentos sessions

Persistent provider sessions

| Command | What it does |
|---|---|
| `agentos sessions attach` | Not available: agents run inside AgentOS and cannot be joined. |
| `agentos sessions inspect` | Show a session and its turns. |
| `agentos sessions message` | Send a message from one session to another. |

#### agentos skills

Skills: texts that say how one kind of work is done

| Command | What it does |
|---|---|
| `agentos skills add` | Copy a skill into your own folder, after you have read it. |
| `agentos skills allow` | Read a skill that came with this project, and let models use it. |
| `agentos skills list` | List your skills and those of this project. |
| `agentos skills refuse` | Do not use a skill that came with this project. |
| `agentos skills remove` | Take one of your own skills out of use. |
| `agentos skills show` | Show all of a skill's text. |

#### agentos state

External project runtime state and explicit legacy migration

| Command | What it does |
|---|---|
| `agentos state migrate` | Explicitly migrate legacy generated .agentos/ state to external AppPaths storage. |

#### agentos tasks

Task graph and reassignment

| Command | What it does |
|---|---|
| `agentos tasks cancel` | Cancel a task, also while it runs in another window. |
| `agentos tasks execute` | Run one task: the free model layer first where it suits, else a coding agent. |
| `agentos tasks explain` | Tell what happened with a task: who, why, what came out, what failed and what it cost. |
| `agentos tasks graph` | Show tasks and what each one waits for. |
| `agentos tasks inspect` | Show a task and its history. |
| `agentos tasks list` | List the tasks of this project. `agentos tasks` does the same. |
| `agentos tasks ownership` | Show which files a task may use. |
| `agentos tasks pause` | Pause a running task. |
| `agentos tasks plan` | Break an objective into tasks without running any. |
| `agentos tasks reassign` | Set the coding agent for a task. |
| `agentos tasks replan` | Plan a request another way after a step has failed. The agents hear what went wrong. |
| `agentos tasks resume` | Make a paused task ready again. |
| `agentos tasks retry` | Make a failed task, or one whose change was not accepted, ready again. |

#### agentos tools

Universal ToolRegistry and MCP catalog inspection

| Command | What it does |
|---|---|
| `agentos tools inspect` | Inspect a single MCP tool schema and description. |
| `agentos tools list` | List canonical tools available to MCP clients. |

#### agentos usage

Truthful inference token and provider usage

| Command | What it does |
|---|---|
| `agentos usage compare` | Compare senior tokens of two runs of the same objective. IDs are in `agentos tasks`. |
| `agentos usage providers` | Show model usage by provider. |

#### agentos verification-approvals

Inspect, explicitly approve, or revoke verification-command execution approvals

| Command | What it does |
|---|---|
| `agentos verification-approvals approve` | Allow one exact check command to run, for 15 minutes. |
| `agentos verification-approvals list` | List check commands and whether they may run. |
| `agentos verification-approvals revoke` | Take back permission for a check command. |

#### agentos workflow

Workflows for this project, built in and your own

| Command | What it does |
|---|---|
| `agentos workflow list` | List all workflows. Your own ones stand last. |
| `agentos workflow new` | Keep a workflow of your own from a file. Without a file it shows you an example. |
| `agentos workflow remove` | Take one of your own workflows away. Built-in ones stay. |
| `agentos workflow run` | Work on a wish with this workflow, like agentos run --workflow. |
| `agentos workflow show` | Show the steps of a workflow, who does them and what they wait for. |

#### agentos workspaces

Task workspaces, locks, and file ownership

| Command | What it does |
|---|---|
| `agentos workspaces gc` | Remove worktrees of finished tasks. Unmerged branches and unsaved changes are kept. |
| `agentos workspaces inspect` | Show a workspace and its locks. |
| `agentos workspaces locks` | List file locks. |
| `agentos workspaces ownership` | Show which files a workspace may use. |

<!-- commands:end -->

## All settings

<!-- settings:begin -->

Generated by `make docs` from `backend/app/config.py`; do not edit.

Most people need none of these. What agents may do and which models are used is set with `agentos policy` and `agentos models`, not here.

AgentOS reads them from the environment of the window in which it starts, never from a `.env` file: one in a project folder could redirect it to other data. For one start: `AGENTOS_CODING_AGENTS=1 agentos`. For always, add a line such as `export AGENTOS_CODING_AGENTS=1` to `~/.zshrc` and open a new window. A value that does not fit stops AgentOS at the start with the name of the setting. Names such as E-15 are experiments, described in `docs/STATUS.md`.

### Behaviour

| Setting | Usual value | What fits | What it does |
|---|---|---|---|
| `AGENTOS_HOST` | `127.0.0.1` | text | Not used: AgentOS opens no network port. |
| `AGENTOS_PORT` | `8000` | a whole number | Not used: AgentOS opens no network port. |
| `AGENTOS_DATABASE_URL` | `agentos.db` in the folder of AGENTOS_HOME | text | Another SQLite database, as sqlite:////full/path/to/file.db. `--database` goes before it. |
| `AGENTOS_LOCAL_TOKEN` | empty | text | Not used: AgentOS opens no network port. |
| `AGENTOS_MAX_GLOBAL_CONCURRENCY` | `2` | a whole number | Steps that the scheduler starts side by side when it gives work to agents by itself. |
| `AGENTOS_MAX_RETRIES` | `3` | a whole number | How often the scheduler tries a step again that failed, before it gives up. |
| `AGENTOS_EXECUTION_TIMEOUT_SECONDS` | `900` | a whole number | How long one turn of a coding agent may take. On a real task it often takes several minutes. |
| `AGENTOS_FIRST_SIGN_SECONDS` | `60` | 15 to 600 | On the ladder: a strong free model has to show within so many seconds that it is at work. Else the next one that you have allowed gets the task. One that has begun may take ten minutes. Without a number of yours, AgentOS learns it for each model from five answers on. Of 56 answers of strong free models 54 began within a minute, the others after 62 and 69 seconds. |
| `AGENTOS_LESSONS` | `1` | `1` or `0` | Rules for free models, learned from what seniors corrected in the same project. |
| `AGENTOS_CODING_AGENTS` | `1` | 1 to 3 | Coding agents at work at the same time, each in a window of its own. If the Mac is short of memory, only one works, whatever is set here. |
| `AGENTOS_LOCAL_MODEL_GB` | `1.5` | 0.5 to 6.0 | Memory that a model of Ollama may take on this Mac, in GB: its weights and the text it holds in mind. The default suits 8 GB. More needs other apps to be closed. |
| `AGENTOS_LOCAL_SESSIONS` | `1` | 1 to 4 | Jobs that Ollama does at the same time. They share one loaded model. The Ollama server has to allow as many: OLLAMA_NUM_PARALLEL. |
| `AGENTOS_LOCAL_MODEL` | empty | text | The model of Ollama that gets small jobs before any other free model, as `ollama list` names it. No limit per minute or day counts them. It stays loaded for a quarter of an hour. |
| `AGENTOS_PLAN_QUESTION` | `1` | `1` or `0` | Ask about a finished plan before anybody works with it. Off: it is shown, and work goes on. |
| `AGENTOS_PLAN_COUNTDOWN_SECONDS` | `10` | 0 to 60 | Where edits are allowed without asking, work begins by itself after this many seconds. |
| `AGENTOS_STRATEGY` | `auto` | typing.Literal['auto', 'tree', 'hybrid', 'senior', 'ladder'] | Who does the work: ``auto`` (AgentOS chooses for each request), ``tree``, ``hybrid`` or ``senior``. A project or a single request can have its own. |
| `AGENTOS_FREE_FIRST` | `0` | `1` or `0` | With ``strategy`` on ``auto``: in projects marked PUBLIC, a strong free model that you have allowed for whole tasks begins with programs, and a senior only comes after your yes. Without private words in the request, and only if the model has requests left today. A trial. |
| `AGENTOS_SENIORS_ONLY_REVIEW` | `1` | `1` or `0` | Seniors plan and judge, free models carry out. A senior names what is wrong, and writes only what no free model could. Off: it dictates corrections. |
| `AGENTOS_SECOND_SENIOR` | `0` | `1` or `0` | A second senior reads every change that a senior had to write itself. Off: strong free models read it. A second senior still comes for access and secrets, for what they doubt, and if none of them is there. |
| `AGENTOS_SEND_ONLY_NEW` | `1` | `1` or `0` | A session of a senior gets of a file only what it does not have yet, and of an edit that did not fit only the places in question. Off: whole files again, as before version 0.2.0. |
| `AGENTOS_ASK_BEFORE_SENIOR` | `1` | `1` or `0` | Ask before Codex, Copilot or Antigravity works on a request, and say what that would cost. One yes counts for the whole request. To name one is a yes. Off: they begin by themselves. |
| `AGENTOS_WAIT_FOR_FREE_SECONDS` | `120` | 0 to 1800 | On the ladder: if all strong free models are busy and one is free again within so many seconds, AgentOS waits for it once for each step, before it asks you what to do. 0: never. |
| `AGENTOS_WORKING_MEMORY` | `1` | `1` or `0` | Findings and failed attempts are kept with the versions of their files, and given to whoever works on these versions next. |
| `AGENTOS_REUSE_RESULTS` | `1` | `1` or `0` | Finished parts of a step that was interrupted are not asked for a second time. |
| `AGENTOS_CONTINUE_SESSIONS` | `1` | `1` or `0` | A senior that is asked again about the same step goes on in its session, if that is cheaper. |
| `AGENTOS_KEEP_RIGHT_SENTENCES` | `0` | `1` or `0` | Ask seniors to leave sentences alone that were traced back to a fact. An experiment (E-15): off until real runs show that it saves quota and that no text gets worse. |
| `AGENTOS_SEVERAL_RESULTS` | `0` | `1` or `0` | E-20: several texts in one request become one part each, without a plan of a senior. |
| `AGENTOS_FIND_LOST_RULES` | `0` | `1` or `0` | E-17: ask whether a shortened or translated text still says all that the old one said. |

### Places and programs

| Setting | Usual value | What it does |
|---|---|---|
| `AGENTOS_HOME` | `~/Library/Application Support/AgentOS` | The folder with the database, project memory, backups and logs. |
| `AGENTOS_PROVIDER_PATH` | not set | Folders in which AgentOS looks for `agy`, `copilot` and `codex`, separated by colons. It then looks nowhere else. Empty means: use no coding agent. |
| `AGENTOS_MCP_CREDENTIAL_REF` | not set | Set by AgentOS in the configuration of an MCP client: the name of the Keychain item with its token. Never the token itself. |
| `AGENTOS_DOOR_KEY` | not set | Set by AgentOS itself, for the small program in the sandbox of an agent that leads to the server for free models. A new one for each run. Do not set it. |
| `AGENTOS_INSIDE_AGENT` | not set | Set by AgentOS for the programs that it starts. Commands that only a person may give then refuse. Do not set it yourself. |

Keys of providers can come from the environment as well, but the Keychain is the better place.

<!-- settings:end -->
