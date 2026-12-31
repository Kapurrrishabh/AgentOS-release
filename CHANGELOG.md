# What is new

Notes for people who use AgentOS, the newest version first. Which version you have: the name of its folder in `~/.agentos`, for example `venv-0.2.0`.

## 0.3.5 (31 December 2026)

The first version for everybody, as a beta.

- **AgentOS runs on Linux, and on Windows in WSL 2.** WSL is the Linux that Microsoft offers as a part of Windows. One line in PowerShell installs AgentOS there, and `agentos` works in the folder of a project on any drive of the computer. Agents, checks and hooks are closed in as on a Mac, with `bubblewrap`. On Windows, Windows itself protects your keys. What is different or missing there stands under "Linux and Windows" in the guide: above all, Copilot and Antigravity cannot be used there yet.
- **On a Mac the closed rooms stay as they are,** letter for letter.
- With Python 3.12, reading a photo ended with an error. The tests had run on 3.13 only.
- **Files with Windows line ends can be changed by free models,** and keep their line ends. Before, each such edit was refused.
- **Tests that use Git pass also with the Git of Homebrew.** It has a settings file in a folder that the closed rooms do not open, and Git gave up over that. Tests of a project then failed although nothing was wrong. All earlier versions with closed rooms have this fault; there, `agentos checks outside` helps.
- A check can no longer read what you type in the terminal while it runs.

## 0.3.4 (31 December 2026)

- **In doubt AgentOS asks, and does not stop without a word.** With `free_first` on, a request that sounds like a security hole, access or personal data brings the question "Who should do it?". Before, a senior was planned at once, for two of 13 harmless tasks on 30 December. You see the whole request, now also a long one, page by page, up to 10,000 characters, and the sentences that made AgentOS careful. What sounds private is judged by the same words as before.
- **The answer "a senior" holds.** No free model on the internet gets anything of that request then: not for a text, not for a question, not for a small job, and not for what you add later. AgentOS knows the request again in another window, also with other spaces or capitals, and each sentence of it that had made it careful, and asks you anew. "Free models" is never taken over: it holds for this request, in this project as it was marked then. Any answer but "Free models" counts as "a senior", also none. So does a request that is too long to be shown (more than 10,000 characters or 240 rows), and one without a terminal. AgentOS keeps only marks of the words, not the words.
- **What you say last counts, also between the plan and `/run`.** If you mark the project for fewer readers after the answer "Free models", a yes for one model or a yes to photos, that yes does not count any more, not even for the second of two photos. It counts again if you mark the project as it was. If you answer "A senior" for the same words in another window, it holds for the plan that was there before, too. The same goes for the reason why you send a change back. In 0.3.2 and 0.3.3 such a request still went to the free model on the ladder, with files of the project, and photos went out on every way. There, plan it anew with `/plan --new` after you have marked the project, or mark it `CONFIDENTIAL`. `/replan` is not enough.
- **A switch holds at once, also for a run that is going on.** After `LOCAL_ONLY` no further request goes to a model on the internet, after `--no-show-pictures`, `PLAN` or `READ_ONLY` no further photo, and after `SECRET` or `INTERNAL` no further search and no further page. A model that you block again, and a step that you cancel or pause, gets nothing more, not even the request, the photo or the search that was waiting for its place. Before, the step went on to its end as it had begun. If you choose another mode for one window against a general `LOCAL_ONLY` (`/mode free_only`), small jobs of this window may go out, until the general settings are saved again. The ladder does not follow it.
- **"No" to a model holds for all work in this project.** If you did not want a model to get the files of a project, it now gets no question, no small job, no photo and no review of it either, and no step is given to it. Before, that held on the ladder only: the next question sent files to the same model. `/run <model>` asks you again. The same goes for "No" to the question whether a model may work on a request that touches access or secrets: then no free model on the internet gets anything of that request, also not a small job that a senior hands out, and also not if you plan the same request anew. **Later work does not tell of it either:** not your words, not why you sent its change back, not what a review found in it. Before, the next question about the same file told free models the reason. If you answer "Free models" for the same words later, all of that is open again.
- **If you cancel a whole request, its open steps are cancelled too.** Before, they stayed ready, and the next `/run` did them. A finished change still waits for your decision.
- **If the general settings are damaged, nothing goes to a model on the internet.** Before, they counted as if nobody had set anything.
- **An access of a connected program that you take back while it waits for an answer gets none.**
- **Photos, and what was seen in them, go only to the providers that the question has named.** Before, a provider that you allowed later could get them in a `PUBLIC` project. If you answer "No" later, no free model hears any more of what was seen.
- **"Harmless" holds in one project.** After `/projects`, AgentOS asks again about the same words.
- **On the ladder a label hides nothing from that question any more.** "Problem: Members can see ..." went to a free model there without one. With `free_first`, AgentOS asks also if you name the steps yourself (`/plan --workflow`).
- **Fewer programs are taken for texts.** "`need 4, free 2` (if several parts are short)" was read as an order for a text, and so were "cut off, ..." and "plan.json agenda". That was so in 4 of 62 tasks used so far, now in one. Where no rule can tell, AgentOS asks "What should come out of it?": a text, or a change of the program. So it does for that one.
- **A line of dashes or dots no longer stops the window.** Twenty dashes behind a word such as "need" or "add" took two seconds, thirty more than a minute, and longer lines practically never ended. So did a list of a dozen short names in quotes with hyphens. Eight of 321 search rules did that, in all earlier versions; there, press Ctrl+C and leave the line out. The rules are written anew and find the same as before: 3 million texts were compared, and another 3.9 million by a reviewer.
- **An overloaded model is left after 60 seconds without a sign of life,** not after 90. Of 56 answers 54 had begun by then. A model that is known to be slower gets more time; one that needs longer every time needs `AGENTOS_FIRST_SIGN_SECONDS`.
- **Installing with one line is prepared** (`scripts/get.sh`). It takes only the package whose checksum it knows, says at once if the Mac does not fit, and keeps the package for the way back and for removing. No version is published yet.
- Jobs that version 0.3.2 put beside the steps of a request no longer count as steps.
- A connected program cannot submit a change again that you have sent back, unless it has changed something, or it is for another branch.
- Five more characters that show as nothing are shown as codes.

## 0.3.3 (not released yet)

- **Free first, a trial, off by default.** `agentos config set free_first on` lets AgentOS choose the ladder by itself in a project marked `PUBLIC`: a strong free model begins with programs, and a senior comes only after your yes. Not if the request sounds like a security hole, access or personal data, and not if the free requests of the day are nearly used up. **AgentOS goes by words here and misses many reports in plain sentences,** such as "Currently members can see the loans of others": for one of those choose `/strategy senior` first. Before, you had to choose the ladder each time, although 17 of 20 unseen tasks were done like that. Whether it is better than the choice of today is being measured.
- **Labels, list marks and numbers in front of a sentence hide no hole any more,** also not several of them. "- Bug: Members can see ..." was planned as an ordinary change, and a small job could say it. Ordinary requests such as "Feature: users can sort the list" are held back in small jobs, too, as they were without the label already.
- **An agent can no longer pass off its own words as yours.** Agents may hand out small jobs. What a job said could count as your request, and so release a private file for a free model. In the worst case a job called itself "objective", and the next window took it for your last request; every agent could do that. A job that called itself "security_reviewer" kept AgentOS from adding a review. Found and closed on 30 December, six ways in all. A file could go out only if it came after the job, and if a free model was allowed for the request: always in a project marked `PUBLIC`, after your yes in other ones, never in a `CONFIDENTIAL` one. A job now has a kind such as `documentation`, never a role of AgentOS, and stands below a step.
- **A connected program can submit a change only for the task that its folder belongs to.**
- **Codex does not search the web by itself any more,** in no session. Before, it was only switched off where Codex has no tools. The search ran at its vendor, and AgentOS did not ask whether the project allows it.
- **What you type to a free model while it works on your request no longer stops it,** if it sounds like a hole. Only this model gets the words: no other one that takes over, no small job and no other request.
- **A long request that sounds like a security hole is not read by a free model while it is planned.** Until now one read it to find out what kind of work it is, if only a label had hidden the hole.
- **Four documents instead of 190:** `README.md`, `docs/USER_GUIDE.md`, `docs/ARCHITECTURE.md` and `docs/STATUS.md`. `make docs` writes the commands and settings into the user guide. The help for `/strategy` now names `ladder` too.
- For testers: `scripts/pack_for_testers.py` packs one file with the program, the installer and the guide.
- Hidden files, such as those of Finder, are no longer packed into the program.

## 0.3.2 (December 2026)

Installed on 29 December 2026 at 19:31. **Not yet ready for production:** it has not been measured with new tasks yet.

- **A security hole that you type as a request is treated like a report, too.** Before, a senior could quote it in a small job for a free model, while working on it and later. Now each finished message is also compared with your requests, if they sound like a hole, access or personal data, with what you added to them later, and with what you typed while an agent was working. It stands in the way of small jobs, and later requests do not tell of it.
- **If you call a request harmless, or allow a model for it, that holds for this one request:** for its own small jobs, also those that a senior gives out, and for no other request and no lesson.
- **For later requests, a label hides nothing any more.** "Objective: Members can see ..." was not recognised, because the sentence began with a label. For the request of now see the known limits.
- **A long ordinary reason keeps no small job away any more.** AgentOS judges the whole reason while you give it. Before, more than 300 characters always counted as private, because the end had been cut off.
- **Other ways to write the same are recognised:** letters written as numbers, separate accents, invisible characters, words joined by `_`, and lines with numbers in front.
- **Faster in large projects.** If a message repeats a report, AgentOS looks whether the words stand in the files of your project already. With 3,000 files that took 1.6 seconds for each request to a free model. Now it takes 0.1 seconds as long as no file changes.
- **In a `SECRET` project AgentOS no longer says "Connect one".** No other senior would get the task either, so it says that.

Known limits:

- Words are compared, no meaning. What a senior says in words of its own, or what stands in a picture, is not noticed. Of requests and what you add to them, fewer than five words do not count.
- **If the request of now begins with a label,** such as "Problem: Members can see ...", AgentOS does not see that it is about a hole, and small jobs may say it. Write such a request without the label.
- In a request for a text, or if you choose the kind of work yourself with `/plan --workflow`, small jobs may say what the request says. For a project where that must not happen: `agentos config set data_class CONFIDENTIAL`.
- One word such as "login" in a long request makes all of that request a report, and two requests that both begin with "guests can bring" are reports for each other. A small job that repeats six such words in a row is then done by a senior or on this Mac. The same holds for five or more words that you type while an agent works, if they sound like a hole: a free model does not go on with that request then. That costs senior credit and no privacy.

## 0.3.1 (December 2026)

Installed on 29 December 2026 at 15:00. **Not yet ready for production:** it has not been measured with new tasks yet.

From a test with 20 unseen tasks on 28 December 2026: 17 were accepted. The first 16 were. Then the best free model had used up its day, and the others were overloaded.

- **Small tasks leave the best free model alone.** A short request in a small project goes to `gemini-3.6-flash` first, so that `gemini-4-helium` still has requests left when a large one comes.
- **Whoever did not answer twice in a row is asked last,** until it answers again or three hours have passed. Nobody is left out: the last one may be the only one that works.
- **You see how many free requests are left today,** before the work begins. If there are few, AgentOS says so, and when new ones come. Google tells nobody how many are left, so AgentOS counts them itself. What you use elsewhere with the same key is not in it.
- **If you report a security hole while you send a change back, it stays away from free models too.** On the ladder AgentOS shows you your words and asks who should correct it. Before, such a report went to the model that had made the change, and the beginning of a long one could reach a small job later. Words about access or personal data were held back already; now AgentOS says so at once.
- **What you report while you send a change back reaches no free model later, whoever repeats it.** Seniors have to know your reports. They can write one into a plan, a small job, an answer, a note or a comment in the program, and version 0.3.0 could send it on from there. Now each finished message is compared with all that you have reported in the project, right before it is sent. Six words in a row are enough. Three things may still go out: your request itself, a reason that you have allowed for this request, and what already stands in the merged files of your project.
- **If you say that nothing in such a reason is confidential, that counts for that request only,** and for the model that does the step. No small job, no lesson and no later request takes the reason along.
- **A question is asked only if your answer counts.** Words that no answer can release, such as those of a diary, are kept back at once.

Known limits (the first and the third one are repaired in 0.3.2):

- Only reasons of a rejection are compared. If you type a hole as a request, a senior does it, but can still quote it later in a small job for a free model, also if you never called it harmless. If you did call it harmless, a lesson can take it along, too. Until that is repaired, set the class `CONFIDENTIAL` for a project with such requests.
- Words are compared, no meaning. What a senior says in words of its own, or what stands in a picture, is not noticed.
- An ordinary reason of more than 300 characters keeps small jobs that repeat it away from free models. That costs senior credit and no privacy.

## 0.3.0 (December 2026)

Installed on 28 December 2026 at 22:11. **Not yet ready for production:** in its first test with 20 unseen tasks, 17 were accepted. The first 16 were. After that the best free models were used up for the day or overloaded.

### New

- **AgentOS chooses who does the work,** before it begins, and says why: one senior alone, the tree with free models, or both. `/strategy`, `agentos run --strategy`, `agentos config set strategy`. The rule is now one senior. The tree is taken where it was as good and clearly cheaper in measured runs, today for texts. To get the old way back: `AGENTOS_STRATEGY=tree`. See [Who does the work](docs/USER_GUIDE.md#5-who-does-the-work).
- **The ladder: a strong free model first, a senior only if you say yes.** `/strategy ladder`. One model does the whole task in one answer, AgentOS runs the tests, and the model repairs once. If that is not enough, you choose between a fresh try, a senior for about so many units, and stop. You have to allow the model and choose the ladder yourself.
- **If the strong free model is overloaded or used up, the next one that you have allowed does the task,** before anybody asks you about a senior. It gets the same message, and you are asked once more whether your files may be sent to it.
- **A model without any sign of life is left after 90 seconds.** AgentOS learns from its earlier answers whether it needs more, at most 180. Before, one refusal took almost five minutes. A model that has begun to think may still take its ten minutes. `AGENTOS_FIRST_SIGN_SECONDS` sets a limit of your own.
- Each free model gets one turn for a step. Two overloaded ones do not hand it back and forth.
- After the ladder, the summary says that the tests of the project passed. Before, it said that nobody had checked whether it works, if the project had no checks set up.
- **No senior begins without your yes.** AgentOS names the agent and what the request will about cost, and your yes counts for that agent and this request only. If its quota is used up, you are asked again before another one takes over. To name one (`/run copilot`) is a yes to that one. Scripts end with exit code 2 instead. To switch the question off: `AGENTOS_ASK_BEFORE_SENIOR=false`.
- **When all strong free models are busy, AgentOS waits by itself once,** if one of them is free again within two minutes (`AGENTOS_WAIT_FOR_FREE_SECONDS`). After that you can go on waiting instead of taking a senior.
- **On the ladder, you say who does a request that sounds private or like a security hole.** AgentOS shows you the whole request and asks: a senior, or free models because nothing in it is confidential. Before, words such as "guests may" or "sign in" held back 4 of 26 ordinary requests. Your answer holds for exactly this request; whatever is added later is judged again. Without an answer, in scripts, and in projects that free models may not read, it stays with a senior.
- **Two used-up models of Google no longer stop the others.** Each of them has limits of its own. Before, all of them paused for an hour.
- **Three more free models can do a whole task alone:** `gemini-3.6-flash`, `gemini-3.7-flash` and `gemini-3.5-flash`. You have to allow each of them with `--senior`. From then on they are kept for whole tasks, because they have few requests a day, and do no small jobs any more.
- **An overloaded model is not asked three times for each small job.** Refused requests count for its day, too. The next free one does it, and only if none can, the first is asked once more.
- **New packages and programs that run by themselves are named before you approve a change,** for Python, JavaScript, Rust, Go and Ruby.
- **You say who may read a project, and until then no free model on the internet gets anything of it.** AgentOS asks once for each project. Four classes: `PUBLIC` (free models may read it), `INTERNAL` (your own accounts and this Mac, a free model only for a request that you allow), `CONFIDENTIAL` (never a free model) and `SECRET` (nothing leaves this Mac). `agentos config set data_class <class>`. **In every project that is there already, free models stop until you have answered.** Every refusal is kept in the audit log. A class survives a restored backup and a moved project, a step stops if you make its project stricter meanwhile, and settings that cannot be read count as `SECRET`.
- Every text is looked at for keys and passwords once more, right before it goes to a model, whoever wrote it.
- **Work with access, secrets or personal data stays away from free models on the internet, whichever way it goes.** Before, one that you had allowed as a senior got it if you named it, if it took over from another senior, or if it was the only one there. Now one place decides for every request. If you name such a model for such work, you are asked first, and your yes counts for this model and this request only. That holds for what a senior hands on, for words that you add later, for photos and for web searches, too. Models that Ollama runs on its own servers, or on another computer, count as on the internet.
- `agentos policy set --whole-task-tokens` says how large such a request may be. Until you raise it, 32,000 tokens for question and answer together.
- **A forecast** of senior credit and time before the work, and **a spending stop** if a request gets much dearer than one senior alone.
- Codex answers changes in a fixed form, so "I fixed it" without a change does not happen any more, and works without tools where everything it needs is in its message. That saves about 6,400 tokens for each session.

- **Agents, checks and hooks in closed rooms.** Copilot and Antigravity run in a sandbox of macOS: they read only the copy of your project and what belongs to them, write only there, and reach only their vendor. Codex reads only the copy, and is not used if it does not confirm that. Without the sandbox nothing starts.
- `agentos checks outside <name>` lets one check of one project run outside of the sandbox, if its tests cannot work closed in.

### Changed

- **Your checks run in the sandbox by default,** without the internet. Tests may start servers on this Mac and reach them. `npm ci` reaches only the index of npm, and install scripts of packages do not run. An "off" from before counts only if you set it again: `agentos policy set --no-sandbox-checks`.
- **New hooks run in the sandbox too.** One that needs more, such as sending a message, gets it with `--own-rights`. A hook that may refuse and cannot run counts as a no.
- **Files that other programs obey** (`.vscode`, `.claude`, `.github/workflows`, `AGENTS.md` and others) change only if you name them under Files. `**` does not name them.
- **Copilot does not get `GH_TOKEN` and `GITHUB_TOKEN` any more,** because they often open all your projects. Sign in with `copilot login`, or set `COPILOT_GITHUB_TOKEN`.
- **A test that fails, or that cannot run to its end, is always said,** also in the question before a merge. Tests of a web service can ask their own server now, and new tests find modules in `src/`. Before, a fault that a test had found could be merged without a word.
- **One coding agent at a time** is the default now. For several windows at once: `AGENTOS_CODING_AGENTS=3`.
- With one senior alone, a program that only reads arguments and files gets no second senior by itself, and you read that before you merge. Access, secrets, personal data, web pages, put-together queries and calls of other programs still do.
- "Do not use data/orders.csv" is respected now. Before, only the bare name worked: with its folder in front, the file could still go to a model.
- `agentos doctor` says whether other accounts can really reach files with open permissions, or whether only a copy of them would be open.

## 0.2.0, repair of 27 December 2026

A repair of privacy, nothing else. Installed on 27 December 2026 at 20:08, build `18fbfbac800b2415`. Before it, free models on the internet could get personal data and access data in several ways.

- **You say who may read a project, and until then no free model on the internet gets anything of it.** AgentOS asks once for each project. Four classes: `PUBLIC` (free models may read it), `INTERNAL` (your own accounts and this Mac, a free model only for a request that you allow), `CONFIDENTIAL` (never a free model) and `SECRET` (nothing leaves this Mac). `agentos config set data_class <class>`. **In every project that is there already, free models stop until you have answered.** Every refusal is kept in the audit log. A class survives a restored backup and a moved project, a step stops if you make its project stricter meanwhile, and settings that cannot be read count as `SECRET`.
- Every text is looked at for keys and passwords once more, right before it goes to a model, whoever wrote it.
- **Work with access, secrets or personal data stays away from free models on the internet, whichever way it goes.** Before, one that you had allowed as a senior got it if you named it, if it took over from another senior, or if it was the only one there. Now one place decides for every request. If you name such a model for such work, you are asked first, and your yes counts for this model and this request only. That holds for what a senior hands on, for words that you add later, for photos and for web searches, too. Models that Ollama runs on its own servers, or on another computer, count as on the internet.
- **One private part keeps the rest of its step here.** What can get the result of a private step or job stays away from free models as well: the other parts, the steps after it, and lessons learned from it.

## 0.2.0 (December 2026)

The database gets new tables. The installer makes a backup first, and `scripts/install.sh --back` returns to the version before. Nothing that you have saved is removed.

### New

- **Any task that ends in files.** Not only code: posts, reports from a table, websites, launch packages and cut videos. Limits that you name, such as words, speaking time or columns, are measured by a program.
- **Free models do the work, seniors plan and judge.** A senior divides a task into parts for up to three free models. It says what is wrong instead of writing it again. The old way: `AGENTOS_SENIORS_ONLY_REVIEW=0`.
- **Up to three senior agents at once**, each in a window of its own. If one has no quota left, the next one takes over the task and its files.
- **Strong API models can work as seniors**, within their free limits and only after you allow them.
- **A shared memory.** An agent gets of a file only what it does not have yet. What was found out about a file stays known as long as the file is unchanged, also for the next agent. Finished parts of an interrupted step are not paid for twice. To look at it: `agentos memory findings`, `agentos memory decisions`, `agentos memory task`, `agentos context inspect`.
- **Take a merged change back:** `/undo`, or `agentos integration undo`. AgentOS shows what would change and makes a new commit, so nothing is lost.
- **Why something was done:** `/why` and `agentos tasks explain <task>` say who did a step, why that one, what the models were given, what it cost and what failed.
- **Who allowed what:** `agentos audit` shows in plain words what agents wanted, what was refused, and what you decided.
- **Your own ways of working.** Settings for one project (`agentos config set`), answers that you give once (`agentos permissions add`), commands of your own before or after a change (`agentos hooks add`), rules in `AGENTS.md`, skills, and profiles with your preferences. What a project brings along by itself is asked about first.
- **What is not finished is said.** If a senior names something that is missing, the question before the merge says so and offers to have it finished. What a review finds after the merge is listed, and corrected if you want.
- **Long requests are read, not guessed.** A free model says whether a request is about a new program, a feature, a bug, restructuring, tests or documents. If none answers, single words decide as before.
- **The plan is shown before the work begins,** and you can say what should be different. What you type during the work is kept and reaches the agent.
- **After a crash, a cut-off upgrade or with a damaged database** AgentOS says what happened and goes on, or names the one command that helps: `agentos doctor`.
- **A local model for the small jobs.** One model of Ollama can do up to four jobs at the same time, without any limit per minute or day: `AGENTOS_LOCAL_MODEL`, `AGENTOS_LOCAL_SESSIONS`, `AGENTOS_LOCAL_MODEL_GB`. Off by default, because a useful one needs 3 to 4 GB of memory.
- **Lessons.** What a senior corrects once, free models are told before the next task: `agentos memory lessons`.
- **`/quality`** shows for a change what was confirmed, what is wrong, and what nobody has checked.
- **Tests for the rules of your request**, for new Python programs. They run in a closed copy without a network, after your yes.
- **Pages, pictures and photos.** Pages are opened in an invisible browser and checked. Pictures go only to a model that you have allowed.
- **Sorting and renaming files in your own folders**, with the whole list before and `agentos files undo` after.
- **Switching an agent or provider off and on:** `/agents off copilot`, `agentos providers disable groq`.
- **Quotas are shown**, also when they are not known. Unknown is never taken for empty.
- **`--json` for scripts**, with exit codes that say whether something is done, failed, needs a person or waits for a decision. See [AgentOS in scripts](docs/USER_GUIDE.md#agentos-in-scripts).
- **An installer** with `--plan`, upgrade and way back: `scripts/install.sh`. And `scripts/uninstall.sh`, which keeps your data.
- **A page with all settings:** [Settings](docs/USER_GUIDE.md#all-settings).

### Changed

- `agentos tasks plan` and `agentos tasks replan` end with an exit code other than 0 if they could not plan, and name commands for the shell instead of `/run`.
- `agentos tasks plan --new` plans a wish again that is open already.
- A step that finds too little memory, or loses its place to another window in the same second, waits and begins by itself. Before, it stopped.
- `agentos run` says so if another window works on the same wish, and ends with a number other than 0. Before, it said that all was done.
- A setting that does not fit, such as `AGENTOS_CODING_AGENTS=9`, is named in one sentence. Before, AgentOS stopped with a page of Python errors.
- `.env.example` is a list to pick from. AgentOS never read a `.env` file.

### Safer

- Programs that a model wrote run in the sandbox of macOS: no network, and none of your other files.
- Files that sound private stay away from free models, unless you name them. A clear "do not use orders.csv" is kept.
- A file belongs to one step at a time, also with two windows.
- Models are allowed one by one for 30 days, and are blocked as soon as one reports a cost.
- An agent or a check that AgentOS has started cannot approve, merge, undo, restore, change settings or give AgentOS new work. Each attempt is recorded.
- Passwords that you type in plain words ("the password is ...") are left out before anything is saved.

### Good to know

- **It does not yet save credit over all.** Measured on 26 December with 16 tasks against Codex alone: on average 22 points fewer hidden checks passed and 22% more senior credit. Small tasks were close in quality, and three of five cost 20 to 58% less. For medium and large work one senior alone was better, cheaper and faster. All numbers: [state and evidence](docs/STATUS.md).
- Free models can be wrong. What nobody has checked is named under each change.
- Automatic tests run on Python 3.13. The installer also takes 3.12 and 3.14.

## 0.1.0 (19 to 23 December 2026)

The first version: a terminal for coding agents, separate copies of a project for each task, changes that you see and approve, commands that run only after your yes, keys in the Keychain, and free models for simple steps.
