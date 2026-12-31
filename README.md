# AgentOS

AgentOS is a program for the terminal. You describe what you want in your own words, for example "Add a subtraction function with tests". AgentOS gives the work to a coding agent or a model, tries the result out in a separate copy, and asks you before anything reaches your project.

It runs on your own computer: a Mac, Linux, or Windows through WSL 2. It needs no server, no Docker and no paid API. What does leave your computer, and how you prevent it, stands in the [user guide](docs/USER_GUIDE.md).

## How well it works today

**Version 0.3.5, 31 December 2026, is the first public beta. It is not ready for production.** What is ready to install stands under [Releases](https://github.com/Kapurrrishabh/AgentOS-release/releases).

- **On Linux and Windows it is new.** All its tests pass there, on computers of GitHub, but nobody has worked with it there yet. Copilot and Antigravity cannot be used there.
- Small and medium changes work well while you watch.
- One strong free model does whole tasks alone. Measured with 0.3.4 on a Mac, on 31 December: 14 of 15 new tasks accepted, with 308 of 309 hidden checks, half of them within four minutes. In a second round it was 13 of 15; one of the two others failed because the free requests of the day were used up. In both rounds: 12 of 15. For production ready the target is 90% of at least 30, in both rounds.
- The free plans allow only a limited number of tasks each day.
- Large work was measured less often than small work.

Every number, the failed experiments and the open points stand in [state and evidence](docs/STATUS.md).

## What it saves, and what it costs

When a free model finishes a task, no paid credit is used at all. A coding agent such as Codex starts only after your yes.

<img src="docs/pictures/1-same-three-projects.png" width="600" alt="The same three sample projects. Paid credit: Codex alone 197,136 units, AgentOS with a free model 0. Hidden checks passed: 99 and 111 of 112. Time: 6 and 21 minutes. Repeated, one of the three gave no result with AgentOS.">

197,136 units are about 2% of a month of Codex. The picture shows one run of each project. When AgentOS did them again, one of the three delivered nothing.

**This way is not the standard.** For programs AgentOS proposes a coding agent at first. To let free models begin, type these two lines in a project that holds nothing confidential. On a free plan, people at the provider may read what is sent:

```bash
agentos config set data_class PUBLIC
agentos config set free_first on
```

<img src="docs/pictures/3-how-a-request-runs.png" width="600" alt="You describe the change, a free model writes it, and your own tests run in a separate copy. If they fail, there is one repair, then a paid agent, but only after your yes. If they pass, you see the change and decide whether your project takes it over.">

No second model reads such a change: your tests judge it, and then you. More pictures: [which ways save credit](docs/pictures/2-which-way-saves-credit.png), [minutes for each task](docs/pictures/4-minutes-per-task.png), [tasks right by version](docs/pictures/5-tasks-right-by-version.png).

## What you need

- One of these, with Git and Python 3.12 or later (the tests run on 3.13, on Linux on 3.12):
  - a Mac with Apple silicon
  - Windows 10 (22H2) or 11 with WSL 2 and Ubuntu 24.04
  - Linux on x86_64 or aarch64, such as Ubuntu 24.04, with `bubblewrap`
- A free key from [Google AI Studio](https://aistudio.google.com/apikey), or a coding agent with your own account: OpenAI Codex, on a Mac also Google Antigravity (`agy`) or GitHub Copilot CLI (`copilot`)
- If you like: free models of other providers, or [Ollama](https://ollama.com) for models on your own computer

## Install

**With one line.**

On a Mac or Linux:

```bash
curl -fsSL https://github.com/Kapurrrishabh/AgentOS-release/releases/download/v0.3.5/get.sh | bash
```

On Windows, in PowerShell:

```powershell
irm https://github.com/Kapurrrishabh/AgentOS-release/releases/download/v0.3.5/install.ps1 | iex
```

Each downloads one package, compares its checksum and starts the installer below. To see first what it would do: on a Mac or Linux end the line with `| bash -s -- --plan`, on Windows begin it with `$env:AGENTOS_PLAN = 1;`. What Windows and Linux need first stands in the [guide](docs/USER_GUIDE.md#linux-and-windows). The package stays in `~/.agentos/package`, for the way back and for removing AgentOS.

**From this source,** on a Mac or Linux:

```bash
scripts/install.sh --plan     # only shows what it would do
scripts/install.sh
```

It makes a Python environment of its own in `~/.agentos`, installs exactly the packages in the lock file, puts the command `agentos` on your `PATH`, and runs `agentos setup` and `agentos doctor`. It never needs an administrator. `--basic` leaves out the packages for Groq, Gemini and Codex.

To upgrade, run it again with the newer source. `scripts/install.sh --back` returns to the version before.

## Use

```bash
cd ~/code/my-project
agentos
```

Type what you want. AgentOS shows who does what, runs the tests, and asks before it takes the change over. Type `?` for the keys. To see the steps without running a model:

```bash
agentos run "Add a subtraction function with tests" --mock
```

## Documents

| Document | For whom |
|---|---|
| [User guide](docs/USER_GUIDE.md) | Everybody who uses AgentOS: first start, privacy, permissions, all commands and settings, troubleshooting |
| [Architecture](docs/ARCHITECTURE.md) | Developers and reviewers: parts, the life of a request, security, decisions |
| [State and evidence](docs/STATUS.md) | What is proven and what is not, release gates, experiments, next steps |
| [What is new](CHANGELOG.md) | The changes of each version |

## Development

```bash
cd backend
python3.13 -m venv .venv
.venv/bin/pip install -e '.[dev,codex,inference]'
cd ..
make test
```

The tests use temporary folders and databases, and never start a real coding agent. `make docs` writes the lists of commands and settings into the user guide. How to pack a file for testers and make a release stands in [Architecture](docs/ARCHITECTURE.md).

## Licence

[Apache License 2.0](LICENSE). You may use, change and pass on AgentOS, also for money. It comes without any warranty.
