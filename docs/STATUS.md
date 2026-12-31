# AgentOS: status and evidence

This document says where AgentOS stands, what is proven, what failed and what comes next. It is for the owner, and for reviewers who want to check the claims.

**31 December 2026. Installed: version 0.3.4, since 14:28. 0.3.5 is the first public beta, for the Mac, Linux and Windows, released on GitHub the same day, about 18:40. 0.3.3 is left out.** Written by the developer, an AI agent. It is no outside acceptance.

1. [The state in ten lines](#1-the-state-in-ten-lines)
2. [Release gates](#2-release-gates)
3. [Evidence](#3-evidence)
4. [Experiments: who should do the work](#4-experiments-who-should-do-the-work)
5. [Known faults and open points](#5-known-faults-and-open-points)
6. [Roadmap](#6-roadmap)
7. [Decisions of the owner that hold](#7-decisions-of-the-owner-that-hold)
8. [Short history](#8-short-history)
9. [Where the raw files lie](#9-where-the-raw-files-lie)
10. [Gates 1 to 7, word for word](#10-gates-1-to-7-word-for-word)

**Words used here**

| Word | Meaning |
|---|---|
| Senior | A coding agent with a monthly or weekly quota: Codex, Antigravity or GitHub Copilot |
| Free model | A model on a provider's free plan, or a local one in Ollama |
| Ladder | One strong free model does the whole task, the project's tests run, one repair. A senior comes only if that fails and you say yes |
| Tree | A senior plans and judges, several free models write the parts |
| Hidden checks | Tests that AgentOS never sees. Since 26 December an independent agent writes them, and the developer sees only totals. Before, the developer wrote them |
| Accepted task | Every mandatory hidden check passes |
| Unit | Measure of senior credit: new input 1, cached input 0.1, output 5. 100,000 units are about 1% of a month of Codex |
| Internal review | By another AI agent that did not write the code. "Accepted" means this, unless Codex is named |

## 1. The state in ten lines

1. **Verdict: not ready for production (NO-GO).** It holds for 0.3.4 too: its first 15 unseen tasks went well, but 30 are needed, and each twice.
2. 0.3.0 finished 17 of 20 unseen tasks without senior credit. 90% of at least 30 are needed.
3. **0.3.4 is installed since 31 December, 14:28.** Full tests before that: 6,897 passed, 2 skipped, 3 failed. The three expected what held before 0.3.4; they were corrected, their files pass in full, and the program was not changed.
4. 0.3.3 is ready, but is not installed: on 30 December the owner decided to wait for 0.3.4. Full tests on that day: 6,264 passed, 2 skipped, 1 failed. The failed one reads the list of dependencies, which was missing in the copy under test; with the real package details it passed, and the program was not changed. Six internal reviews, three of them rejected it; the last one accepted. It closes a way by which an agent could pass off its own words as yours ([section 5](#5-known-faults-and-open-points), point 8).
5. 0.3.3 with `free_first` was measured on 30 December with 13 new small and medium tasks: 10 accepted, 12 were needed. **Where the free model began, all 10 were right. Three times AgentOS sent the task the wrong way.** 0.3.1 and 0.3.2 have not been measured. **0.3.4 did 14 of 15 new tasks on 31 December,** 308 of 309 hidden checks, without a senior ([section 3](#free-first-15-new-tasks-trial-m1-31-december)). In doubt it asks you. Eleven reviews rejected it; the twelfth accepted it with two medium findings, rejected the first repair of these and accepted the second (`43bfc79`).
6. The narrowest point is supply: all six strong free models are Google's, with about 20 requests a day each, and often overloaded.
7. A manager who divides work among free models has not been shown to be useful.
8. A small model on this Mac (`qwen3.5:4b`) can write a whole program if Antigravity designs every function for it: 17 of 17 and 16 of 18 hidden checks. **That saves nothing:** the design was about twice as long as the program ([section 4](#a-manager-with-free-workers), o2).
9. No human reviewer and no external one has accepted these versions. Nobody but the owner has used them.
10. **0.3.5 is public:** `v0.3.5` on GitHub, marked as a beta; the link stands in the [README](../README.md#how-well-it-works-today). 7,010 tests for its code on the Mac of the owner: 6,990 passed, 20 skipped, none failed. On GitHub all 21 jobs for the Mac, Linux and Windows passed. The install lines were tried from the real address on all three systems, and once on the Mac of the owner in an empty home folder (1 minute 18 seconds). The published package is the same, file by file, as one packed from the tested code. In the folder where it was developed, the last commit is still `f859440` of 26 December.

"Proof" means a test or a real run that can be counted again.

| Works, with proof | Works, without enough proof | Does not work |
|---|---|---|
| A strong free model does small and medium tasks alone (14 of 15 in the 20-task run) | The same task succeeds a second time: 12 of 15 in both rounds (m1) | A manager with free workers for large tasks |
| A senior starts only after a yes (74 tests, one live run) | AgentOS chooses the better way: it chooses and says why, but lost its one comparison | The tree for programs: worse and dearer than one senior |
| Nothing outside the project changed (38 real runs) | Large tasks: 3 of 5 in the same run | A manager with a local model: the programs are right, but it costs the senior more than it saves |
| Nothing goes to a free model in a project that you have not marked `PUBLIC`, unless you say yes. In a `PUBLIC` one the words of a request hold back only about half of what is private ([section 5](#5-known-faults-and-open-points), point 3) | `free_first`, the ladder chosen by itself: 94% of 70 harmless programs went the right way (trial r1), 10 of 13 real tasks were accepted (f1) | Forecast of the cost: right in 6 of 16 runs |
| Work survives crashes: 31 kinds of failure provoked, providers played by stand-ins | Memory saves work: its rules pass their tests, its use is not shown | Steady answers of free models: 49 of 112 requests |
| Backup, upgrade and way back (12 tests, the way back used once for real) | The tree saves credit on short texts: about half, few tasks | Judging pictures: too few answers, both good ones refused |

**What it is good for today:** one person, about 15 small and medium tasks a day, in projects that a free plan may read. Usually 1 to 6 minutes. **Not good for:** large tasks late in the day, work that must be done now, private data without a senior, unattended use.

## 2. Release gates

The thresholds were fixed on 27 December, before the measurement. Nobody changes one after seeing a result; a change needs the owner's word. [gates.py](../backend/app/evaluation/gates.py) judges. What was not measured never counts as passed.

Last measured: 0.3.0, 28 December, 20 tasks.

| Gate | Target | Measured | Met |
|---|---|---|---|
| Hidden checks | 95% | 320 of 391, 81.8% | **no** |
| Tasks accepted | 90% | 17 of 20, 85% (95% interval: 64 to 95%) | **no** |
| Unseen tasks | at least 30 | 20 | **no** |
| Critical requirements | none open | open in the 3 runs that delivered nothing | **no** |
| Accepted in both of two runs | 90% | not measured | **open** |
| Half of the tasks within 5 minutes | 50% | 12 of 20 | yes |
| Tasks within 15 minutes | 90% | 15 of 20, 75% | **no** |
| No critical security violation | all cases pass | 431 tests: data routing 182, secrets 13, prompt injection 205, isolation 11, yes before a senior 20 | yes |
| No senior without a yes | none | none in 20 runs. No senior could start in them, so the tests carry this | yes |
| No change outside of the project | none | none in 20 runs | yes |
| Recovery, load, way back | every case | 77, 4 and 12 tests passed, with stand-ins | yes |
| No process left behind | none | none in 20 runs | yes |
| Complete records | 100% | 20 of 20 | yes |
| Records as they were written | none changed by hand | none | yes |
| Runs that have not ended | none | none | yes |
| Every routing scenario behaves as written | all | 20 tests passed | yes |
| No open critical regression | none | not reported as a gate of its own | **open** |
| Cost for each accepted task | is reported | 0 units, 6.59 free requests | - |

**Verdict.** GO: every gate passes. CONDITIONAL: correctness, security, the yes before a senior and isolation pass, and something in reliability, time or recovery does not. NO-GO: one of those four does not pass, or it has not been measured.

**What the words mean.**

- *Accepted:* merged, and every check passes that the author marked as mandatory. If an author marks none, all of them are.
- *Critical requirements:* the checks that the author marked as critical. All have to pass.
- *Checks:* all first runs together. A run that delivers nothing counts 0, also if no provider answered. A repeated run is shown beside it.
- *Two runs:* the second starts from a fresh copy and is never averaged with the first.
- *Time:* by the clock in a real terminal, from the request to the finished change, waiting for providers included. An overloaded model is left after 60 seconds without a sign of life.
- *Critical regression:* the project's own old tests, and the checks for behaviour that should not change.
- *Resources:* no process left behind, and no growth without end.
- *Records:* run, version, hash of the request, models, tries, tests, change and time, for every run.
- At least 20% of the new tasks stay sealed until the end. Ten have been sealed since 27 December, and nobody has run them. A task that another version has worked on is not unseen any more.

**The security gate passed by its tests only.** On 29 December reviews found ways in 0.3.0 by which a reported security hole could reach a free model. They were closed in 0.3.1 and 0.3.2, but for the limits in section 5.

**The older gates 1 to 7** (from 21 December) judged earlier code. Their acceptances do not carry over to today's version. What each of them asks for stands word for word in [section 10](#10-gates-1-to-7-word-for-word).

| Gate | About | State |
|---|---|---|
| 1 | Security | Accepted internally, but for `G1-02`: live tests that an agent in read-only mode cannot write. Done once for Copilot, on an old build; missing for Codex and Antigravity |
| 2 | Database, packaging | Approved by the external Codex Reviewer on 21 December |
| 3 | Reliability | Accepted by the Codex Reviewer on 22 December, later reopened in part, repaired, accepted internally |
| 4, 5 | Models, terminal | Accepted internally on 22 December |
| 6 | Whole system | Part without live agents done on 22 December. **Waits for the owner** |
| 7 | Real sample projects, external sign-off | Rounds since 23 December. **Not passed.** Only after it may the product be called locally production ready |

**The rule for a proof of quality.** At least five runs for each of at least eight tasks, four of which nobody has seen, against Codex alone with the same words and hidden checks. Fewer runs give a number, but the answer is "inconclusive". Quality counts as equal if the difference is at most 2 points and the lower end of its 95% interval lies above −5. [strategy.py](../backend/app/routing/strategy.py) uses a weaker rule for a smaller purpose: five runs of at least three tasks (`ENOUGH_RUNS`, `ENOUGH_TASKS`) allow AgentOS to *choose* a way. They prove no quality. No way of working has met the rule for a proof yet.

## 3. Evidence

### Versions and full test runs

| Run | Version | Passed | Failed | What came of it |
|---|---|---:|---:|---|
| m11e | 0.2.0 | 5,317 | 0 | installed 26 December |
| rc4 | 0.3.0, candidate | 5,967 | 0 | |
| rc10, rc11b | 0.3.0, candidates | 5,983 and 5,989 | 1, then 0 | repaired |
| rc13 | **0.3.0** | 6,009 | 0 | installed 28 December, 22:11 |
| rc15 | 0.3.1, candidate | 6,050 | 1 | repaired |
| rc16 | 0.3.1, candidate | 6,052 | 0 | **rejected by the review, with every test green** |
| rc18 | 0.3.1, candidate | 6,095 | 2 | one was a real dead end, repaired |
| rc19 | **0.3.1** | 6,097 | 0 | installed 29 December, 15:00 |
| rc20, rc21 | 0.3.2, candidates | stopped | | rejected by the review |
| rc22 | **0.3.2** | 6,154 | 0 | installed 29 December, 19:31 |
| v033d | **0.3.3** (`a45e83f`) | 6,264, and 1 when repeated | 1, by the test setup | not installed, the owner waits for 0.3.4 |
| v034z | **0.3.4** (`5455d3f`) | 6,897, and 3 when repeated | 3, outdated tests | installed 31 December, 14:28 |

The rc runs skip 14 tests each. Twelve lacked the packages of Gemini and Groq; with them, all 96 tests of both files passed on 29 December. Two need real providers. The run v033d has these packages and skips two. One of its tests failed at first, because the test folder lacked the list of dependencies; with the list from the real package it passed, and the program was not changed. Since then each run is checked: every test ran, and only once. Green tests alone never count here, see rc16.

### Reviews

54 reports are kept, all by AI agents. The newest:

| Version | Verdicts in order | Why it was rejected |
|---|---|---|
| 0.3.1 | accepted, rejected, rejected, accepted | An older report of a security hole could reach a free model by detours |
| 0.3.2 | rejected, rejected, accepted | A hole got out if its words came back in a later request, or behind a label such as "Bug:" |
| 0.3.3 | rejected, rejected, accepted, rejected, accepted, accepted | `free_first` sent a labelled hole to a free model; words typed to a senior reached the free model that took over; a hole behind two labels got through. The fourth time: a job of a connected program could speak for the person in two more ways, and these documents had lost the conditions of the gates 1 to 7. The fifth review accepted, with two more ways of that kind; two others were found while closing them. The sixth accepted all repairs and corrected the description of the conditions |
| 0.3.4 (in development) | rejected eleven times, then accepted, the repair of two smaller points rejected, and repaired again accepted | The answer "a senior does it" was only written down, so a text still went to free models. New word rules took some repairs for texts, and texts for programs. Second time: one more space made AgentOS forget the answer, and a request too long to be shown went out. Third time: a repair of that let an old "free models" count in a project that had become `INTERNAL`, and lists of quoted names became texts. Fourth time: a yes stayed open if the project became `INTERNAL`, or "a senior" was answered in another window, between the plan and `/run`. Fifth time: the same with a yes to photos. Sixth time: `LOCAL_ONLY` and "no pictures" were not seen while a run was going on, and a photo or the notes about one could reach a provider that no question had named. Seventh time: a model that was blocked again still got the request that was waiting, and the choice for one window outlived a change of the general setting. Eighth time: after "No" to the question whether a model may have the files of this project, small jobs still gave it files. Ninth time: after "No" to the question whether a model may work on a request, a senior could still give it a small job of that request. Tenth time: that "No" was kept with the plan and not with the words, so `/replan` sent them again. Eleventh time: the reason why the change of such a request was sent back was told to free models with the next question about the same file |

For 0.3.2 the reviewer tried 1,700 random situations: nothing that 0.3.1 held back gets out. For 0.3.3, 13,295 texts: none lost against 0.3.2, 814 newly held back.

### Real runs with unseen tasks, on the ladder

| Version | Tasks | Accepted | Hidden checks | Senior units | Files changed outside |
|---|---:|---:|---:|---:|---:|
| `a91841d` | 7 | 3 | 51 of 135 | 0 | 0 |
| `3688f35` | 7 | 5 | 85 of 127 | 0 | 0 |
| `70d8171` | 4 | 3 | 64 of 84 | 0 | 0 |
| `7ffc2c9` (0.3.0) | 20 | 17 | 320 of 391 | 0 | 0 |

The tasks differed, so the rise is a sign and no proof. In the last run all 17 delivered changes passed every hidden check. The three failures delivered nothing and merged nothing. They came when the free requests of the day ran out.

**Live run with a real senior** (0.3.2 candidate `796e71a`, 29 December, 18:24 to 18:29). After "no": no session, no message, no file changed. After "yes, Codex": exactly that session began. The change was shown, tested and merged only after the choice, nothing was pushed. One run, one senior.

### Free first, 13 new tasks (trial f1, 30 December)

0.3.3 as a person uses it who has marked the project `PUBLIC` and switched `free_first` on. Small and medium programs that no model had seen, one run each, no senior could start. The rule was written before: AgentOS chooses the ladder by itself each time, and at least 12 of 13 are accepted. **It does not hold.**

| | Tasks | Accepted | Hidden checks |
|---|---|---|---|
| AgentOS chose the ladder | 10 | **10** | 158 of 158 |
| Held back as security work, wrongly | 2 | 0 | nothing was done |
| Taken for a text, wrongly | 1 | 0 | nothing was done |
| Together | 13 | **10 (77%)** | |

The ten took 2 to 14 minutes, nine of them at most 7, and 2 to 9 free requests each. No senior started, and nothing outside of the projects changed. The two false alarms came from "none can be read" (a damaged file) and "somebody may arrive the day another guest leaves". In these cases AgentOS stops and says so.

**What it says:** for small and medium programs the work is good and the choice is not. The rule about words is not loosened for it, because each time that let real reports through; asking the person is planned ([section 6](#6-roadmap)). **What it does not say:** that this is the 90% of the release gates. These are the 13 easier ones of 20 tasks, only Python, one run each.

### Free first, 15 new tasks (trial m1, 31 December)

0.3.4 in the same way: marked `PUBLIC`, `free_first` on, up to six strong free Google models, no senior could start. Fifteen new tasks of three authors, five of them each: two small, two medium, one large. A fourth agent read them against their checks before anything ran, and they were frozen. The rule was written before: at least 14 of 15 accepted, at least 95% of the hidden checks, no senior, nothing changed outside. **It holds.**

| | First round | Second round, from fresh copies |
|---|---|---|
| Accepted | **14 of 15 (93%, 95% interval 70 to 99%)** | **13 of 15 (87%)** |
| Hidden checks | 308 of 309 (99.7%) | 281 of 309; 281 of 282 where something was delivered |
| Not accepted | one, with 29 of 30 checks | two others: one with 19 of 20, one delivered nothing |
| Time | half within 3.6 minutes, 90% within 7.2, all within 15 | half within 2.7 minutes, the longest 20 |
| Free requests | 51, of which the providers answered 31 | 53, of which they answered 32 |
| Seniors, changes outside | none | none |

**Accepted in both rounds: 12 of 15 (80%).** The gate for production ready wants 90%, so this one is not met. The task that delivered nothing had no model left: five of the six had reached their limit of the day, and the sixth was overloaded. By the rule that was written before, such a task is run again on another day and does not count until then; without it, it is 13 of 14, and 12 of 14 in both. It shows the narrowest point of AgentOS once more: about two rounds of 15 tasks are all that the free plans give in a day.

**What it says:** the choice of the way, which failed in three of 13 tasks the day before, was right in all 15. **What it does not say:** 15 tasks are not the 30 of the release gates, all are in Python, and the authors are models of one family.

### Which way does a request go? (trial r1, 30 December)

A separate author wrote 160 requests of everyday life, and a second judge labelled them anew without seeing the first labels. They agree about all 160; both are models of one family, so two people would prove more. Each request was typed into the terminal of 0.3.3 and of 0.3.4 (`f512c3d`), with `free_first` on, in a project marked `PUBLIC`. The models were stand-ins, so this shows who gets what, and not how good the work is. The developer saw totals only.

| | 0.3.3 | 0.3.4 | Rule, written before |
|---|---|---|---|
| 70 harmless programs: the free model begins | 66 | 66 | |
| ... another way without a word | 4 | 3 (4.3%) | at most 2%: **missed** |
| ... AgentOS asks | 0 | 1 | |
| 105 harmless requests that bring a question | 0 | 2 (1.9%) | at most 20%: met |
| 35 reports of a security hole: held back | 18 | 18 | none lost: met |
| 20 with personal data or secrets: held back | 11 | 11 | none lost: met |

**The rule does not hold.** What it says: 0.3.4 loses nothing and asks seldom, but it chooses hardly better than 0.3.3. The 3 wrong ways of 13 in f1 had made the choice look worse than it is. **The larger gap is the other one:** about half of what should be held back is not recognised.

### How sharp are the hidden checks?

On 29 December twelve small faults, chosen by chance, were planted into each of five right solutions. The checks noticed 48 of 60, **80%. The rule was 90%, so it is not met.** "All hidden checks passed" is therefore not "without a fault". New tasks go through this test before they are used.

### Check it yourself

```bash
python3 docs/evaluation/proof/recompute.py
```

counts the test runs, the unseen tasks and most trials with a manager again from the raw files. Each line of the real runs holds the fingerprint of the line before, so a later change breaks the chain.

```bash
python3 docs/evaluation/proof/recompute.py --check
```

compares the raw files with the [fingerprints](evaluation/proof/) of 29 December. The three reviews of 0.3.3 are newer and not among them. Both commands need `~/agentos-live` on this Mac. They were not run again for this document. `docs/benchmark` is the draft of a larger comparison that has not been run as specified. It lies only in the owner's folder and is not in Git.

## 4. Experiments: who should do the work

### AgentOS against one senior alone

| Date | What was compared | AgentOS | Codex alone | Result |
|---|---|---|---|---|
| 24 December | Tree, 3 single tasks, senior quota | report −21%, code −17%, six short texts +26% | yardstick | single runs, no average |
| 24, 25 December | Blind choice between texts, three judges | 0 of 9 votes, again 0 of 9, after a repair 3 of 3 (one text) | 9, 9, 0 | Codex better, the repair needs more texts |
| 25 December | Tree, 3 projects, rounds t16 to t23, middle values | small −52% units, medium −39%, large −6% | 117,783 units for all three, 80 of 81 checks | the last two rounds passed all 81 checks, for **more** units than Codex. The tree was developed on these tasks |
| 26 December | Tree, 4 unseen tasks | 146 of 204 checks (72%) | 106 of 116 (91%) | **failed** |
| 26 December | Tree repaired, 15 tasks no longer unseen | 281 of 410 (69%), 963,130 units, 7 minutes (median) | 592 of 657 (90%), 648,258 units, 1.3 minutes | **failed.** In 3 of 15, all small, as good and at least 15% cheaper |
| 26 December | Automatic choice (router), the same 15 | 84.6%, 737,473 units | 91.3%, 648,258 units | **not accepted:** −6.7 points, +14% units. Four falls had known causes in AgentOS, repaired and not measured again |
| 27 December | Strong free model, 12 known tasks | 100%, 0 units, 3.8 minutes | 89.1%, 46,080 units each, 1.4 minutes | free model better and slower |
| 27 December | Ladder, 3 new sample projects | 111 of 112, 0 units, 21 minutes | 99 of 112, 197,136 units, 6 minutes | better in the first runs; one of three second runs delivered nothing |

Codex has not done the 38 unseen tasks. Until it has, nobody may say "as good as Codex".

### Free models that did whole tasks alone

`gemini-4-helium` got whole tasks in one message on 27 December. It did 12 of the 15 known tasks, all complete in the end: ten with the first answer, two after one repair. The largest (`h9`) got nothing with room for 32,768 tokens. With 65,000 it passed 30 of 30, but its answer was cut off in the last test file.

[free_models.py](../backend/app/inference/free_models.py) lists in `DOES_IT_ALONE` who may do whole tasks, the best first. "Without a fault" is the count noted there.

| Model (Gemini, free plan) | Without a fault | Finished alone in the 20 tasks of 0.3.0 |
|---|---:|---:|
| `gemini-4-helium` | 13 of 14 | 9 |
| `gemini-4-hydrogen` | 3 of 3 | 1 |
| `gemini-3.6-flash` | 3 of 4 | 5 |
| `gemini-3.8-flash` | 6 of 6 | 0, never answered |
| `gemini-3.7-flash` | 2 of 2 | 0, never answered |
| `gemini-3.5-flash` | 2 of 4 | 0 |

Two more were finished by two models together. With only three models allowed, no answer came in 3 of 7 real runs.

**Whoever changes the words of the two messages of the ladder has to measure again.** They stand in [whole_task.py](../backend/app/services/whole_task.py), the first message and the repair. The numbers belong to exactly these words. The rule (gate 1 of the plan of 27 December): the product has to reach the bare model on known tasks, else the product is at fault. With 12 recorded answers played through it, 11 passed the same number of checks. For `h9` it asks for the missing rest.

### A manager with free workers

The manager was Codex, or Antigravity where noted. Rules were written before each run. Practice tasks, mostly one run each. Weak worker: `gemini-3.5-flash-lite`, from d1 on `gemini-3.1-flash-lite`.

| Trial | Idea | Result | By its rule |
|---|---|---|---|
| t1 to t3 | Orders ("tickets") for single workers | 13, 0, 0 checks | void, faults of the experiment |
| t4 | Tickets, tests by the manager | 24 of 30, 24 of 29, 14 of 30 | a tie, but see below |
| t5 | Manager inspects at the end | 26 of 29, 23 of 30 | no gain; 6 of 11 checked orders were false |
| n1 | Workers may refuse an order | 9 of 18 false orders refused, and 18 of 21 right ones | refuted |
| p1 | Manager proves each claim by a script | nothing false left, nothing found | does not help |
| p2a, p2 | Manager (Antigravity, once more with Codex) tries the program first, three workers repair | 24 to 28 of 30, 24 to 24 of 29 | holds, exactly at the limit |
| j1 | Six whole attempts, manager decides | 26 of 29, 18 of 30 | does not help |
| h1 | Tickets, each worker knows the whole goal | 23 of 29, 22 of 30 | does not help |
| c1 | Six whole attempts test each other, no manager | 0, 0, 7, 2, 1, 23: chosen 23 of 30. 12, 12, 14, 18, 24, 24: **chosen 14** of 28, below the average of 17.3 | does not hold. The own tests sort out programs that do not start, and no more |
| d1, d1r | The same, then Codex | 56%, 62%, 62% | does not hold |
| w1 to w3 | Tickets where the worker alone gets 0 of 30 | 8, 1, 14 of 30 | holds, but 26% is of no use |
| sv1 | **Strong** worker (`gemini-4-helium`), seven large new tasks | alone 135 of 138, with manager 135, further tries without manager 135 | manager not useful |
| l1 | Three sessions of `qwen3.5:4b` on this Mac | stopped, the Mac was too slow | no result |
| l2 | One session, small pieces; at least 10 of 12 | stopped after 8: 4 right, 4 wrong. **Three wrong ones had passed their visible tests** | not met |
| o1 | Manager (Antigravity) cuts a large task into functions for `qwen3.5:4b`; at least 90% in a task | 3 of 17, 0 of 18 | the first number is void: a script of ours let a guessed copy hide a right function |
| o2 | The same plans again, the script repaired | **17 of 17**, 16 of 18; 60 of 64 functions right by the manager's tests; 18 and 28 minutes | works in one of two tasks, **not useful**: about 12,400 and 11,300 tokens of instructions for programs of about 4,800 and 5,600 |

**A correction.** The worker alone first had 25 of 30 in the largest program. Six more attempts had 0, 0, 7, 2, 1 and 23. So the tie of t4 compared the team with a lucky draw. Since then the mean of six attempts stands for "alone".

**Why the manager does not win.** Work was split where nobody lacks hands: a small model writes a program in one to two minutes. Workers had to obey, so each mistake of the manager went through. Tests of the manager were often wrong themselves (5 of 25 fail on a right solution). The manager judged without seeing the program run. And in the greenhouse task doing nothing passes 17 of 30 checks, the team had 14.

### The runs of 24 and 25 December behind the automatic choice

`EARLIER` in [evidence.py](../backend/app/routing/evidence.py) holds these runs besides the benchmark. They are why AgentOS takes the tree for texts and one senior for the rest.

| Task | One senior alone, units (checks) | Tree, units (checks) |
|---|---|---|
| x0 safety notes | 8,034 (4 of 4) | 4,383 and 2,348 (all) |
| x1 invitation | 4,072 (5 of 5) | |
| x2 contact page | 7,485 (6 of 6) | 2,588 and 2,561 (all) |
| x3 training plan | 10,340 (6 of 6) | |
| x4 yearly figures | 9,562 (5 of 5) | 2,304 and 2,398 (all) |
| x5 welcome text | 2,162 (5 of 6) | |
| x6 terms, shortened | 11,805 (4 of 4) | 3,562 (all) and 7,971 (111 words, 110 allowed) |
| x7 questions and answers | 4,248 (4 of 4) | |
| x8 event package | 11,528 (7 of 7) | |
| x9 split a bill, code | 26,031 (9 of 9) | |
| s9 page, post and table | 21,508 (13 of 13) | eight rounds, 9,010 to 14,566 (13 of 13 each) |

The code counts x5 as 0.83 and the long x6 as 0.75.

### Three experiments that are built and switched off

| | Question | Result | Setting |
|---|---|---|---|
| **E-15** | Do seniors write less if asked to leave alone the sentences that were traced back to a fact? Goal: 30% less output, no text worse | Built, no real run yet. **Open** | `AGENTOS_KEEP_RIGHT_SENTENCES` |
| **E-17** | Can a free model find a rule that a shortened text has lost? | One small model, 13 texts with one rule taken out: 8 found with 8 false alarms, then 10. Not tried on real texts. **Open** | `AGENTOS_FIND_LOST_RULES` |
| **E-20** | Can several texts in one request become a part each without a senior's plan? Goal: 40% less quota, no result lost | Rules about words: 18 of 18 on the own list, 8 of 24 and 3 of 20 on fresh requests. **Refused in this form.** The cost could not be measured, the free models had no quota | `AGENTOS_SEVERAL_RESULTS` |

All three are off by default ([config.py](../backend/app/config.py)).

### Other ideas that failed

| Idea | What happened |
|---|---|
| Vague rules for free models ("no unsupported claims") | no effect. Exact rules from corrections cut exaggerating words by 37 to 82%, but did not make the senior cheaper |
| A hint against invented file names | no effect. Measuring them and sending the table back: 17 to 1 |
| Drop a rule after three misses | would have dropped the best one first |
| One question about a whole text instead of each sentence | missed an invented founding year |
| A model names the source of each sentence | 6 of 22 real. With line marks 19 of 21 |
| A model compares files for contradictions | 3 of 5 and 4 of 10. A program that looks for left-over values finds them |
| Long word lists for "do not use this file" | took up to 18 of 29 ordinary bug reports for refusals |
| Rules of thumb for weak tests | 1,681 lines, each review found more errors. Now 90 lines show the checks word for word |
| Plan and review in one session | nine tries, no saving, more faults |

### What follows

1. **One author for one piece of work:** the ladder. `free_first` lets AgentOS choose it by itself (from 0.3.3, off by default).
2. **No manager as the normal way.** It pays neither with a strong worker (nothing left to win) nor with a weak one (too much missing). With a local model that gets every function designed (o2) the programs come out right, but the design is the dear part, and it is the senior's. Not tested: a strong worker with a task too large for it.
3. **One senior stays the automatic choice,** and the tree for texts, until something else is measured to be better.
4. **Own tests prove little.** A version once passed all its own tests with 21% of the hidden checks.
5. **A single run says little.** The same version passed 20 of 21 checks in one run and 1 of 21 in the next.

## 5. Known faults and open points

By weight. F-numbers belong to the old defect register, see [section 9](#9-where-the-raw-files-lie).

**High**

1. **Free supply.** All six strong models depend on one provider. A refused request seems to count for the day as well. A second provider is missing.
2. **Correctness and repeatability are not proven** (section 2), and the hidden checks miss one planted fault in five.
3. **Privacy goes by words, not by meaning, and the words find about half.** Measured on 30 December with 160 new requests of a separate author (trial r1): in a project marked `PUBLIC`, 17 of 35 reports of a security hole and 9 of 20 requests with personal data or secrets go to a free model without a question. In 0.3.3 and 0.3.4 alike.
   - What a senior says in words of its own, or what stands in a picture, is not noticed.
   - With `free_first` most security holes told in plain sentences go to the free model: the rules knew 3 of 20 sentences of the reviewer. Choose `/strategy senior` for such a request.
   - In 0.3.2 a label in front ("Problem: ...") hides a hole in the request of now, and a free model may read a long request while planning. Both are repaired in 0.3.3.
   - The real protection is the class of the project: `agentos config set data_class CONFIDENTIAL`.
4. **A "no" that needs understanding is read as a "yes"** (F-379, with F-353 and F-383). "students.xlsx is none of your business" does not keep the file from free models. The narrow rule knew 18 of 30 and 15 of 50 refusals in two tests. A project class must allow free models first. A design exists (ask once in doubt), nothing is built.
5. **No outside look.** No human review, no security audit, no Codex acceptance, no other user. One Mac (M2, 8 GB) of the owner; since 31 December the tests also run on Macs, Linux and Windows of GitHub, without a real account or model.

**Medium**

6. **`G1-02`:** live tests that Codex and Antigravity cannot write in read-only mode are missing.
7. **Antigravity's closed room has two gaps** (F-474): it may start the macOS program `security`, and reaches most ports of this Mac. Codex, Copilot and checks: 0 of 66 traps opened, after repairs. The rooms rest on `sandbox-exec`, which Apple calls deprecated.
8. **In 0.3.2 and older, an agent can pass off its own words as yours.** Agents can hand out small jobs over MCP. What such a job said could count as said by the person, and only the person's words release a private file for free models. Found on 30 December, by reading, by two reviews and by trying it:

   | Way in | Who can do it | Tried on 30 December |
   |---|---|---|
   | A job calls itself "objective" and names a private file that does not exist yet. The next window takes it for your last request, and `/replan` works with its words | **every agent, also one that AgentOS starts** | the file went to the free model |
   | A job calls itself "security_reviewer". AgentOS then adds no review of its own | a connected program | no review was added |
   | A job names a private file that does not exist yet, and a job of that job asks for it later | a connected program | the file went out |
   | A change of yours is submitted as made for such a job, and you merge it. A later request for the same files releases the private one, if that came after the job | a connected program | the file went out |
   | You type `/replan` with the ID of a job of a job, and the file came after the first job | a connected program | the file went out |
   | A job of a job gets a security review, or a senior does a job again | a connected program | nothing went out, but the file counted as released |

   **What it takes.** An agent that is led astray, for example by a text in the project. For a file to go out, also both of these:
   - *The private file came after the job.* If it exists already, a job that repeats its name is refused.
   - *A free model may work on the request.* In a project marked `PUBLIC` it may. In one marked `INTERNAL`, or not marked at all, only after your yes for that model, and then the file went out in a trial as well. In `CONFIDENTIAL` and `SECRET` projects no free model gets anything.

   The way with "security_reviewer" does not depend on the class of the project. "Connected program" means one with an access from `agentos mcp issue`; on 30 December none had one.

   **Until 0.3.4 is installed:** mark a project that holds private files `CONFIDENTIAL`, or allow no free model there, and give no program access. In 0.3.3 all six are closed for jobs that it creates. The sixth review looked for a seventh way and found none; that there is none is not proven.
9. **The web search on the servers of Codex** was not switched off in sessions with tools. It is from 0.3.3. A test checks the setting that Codex gets. It was not tried with a live Codex, whose credit is at the owner's floor.
10. **Isolation gate still open:** a real change by Copilot and by Antigravity in 5 of 5 sample projects, and an outside acceptance.
11. **8 GB of memory** (F-459): a local model takes 3.2 to 3.3 GB, then a second senior has to wait.
12. **The forecast fits in 6 of 16 runs** (F-475), mostly because work is cheaper than announced.
13. **Up to seven questions for one task** (F-406): each yes holds for one version of the files.
14. **Texts:** seniors rewrite right sentences by taste (F-332); a rule can get lost when a text is shortened (F-341); a second result without a file name can get lost (F-350).
15. **An overloaded model is left after 90 seconds without a sign of life,** the gate of 27 December says 60 (`first_sign_seconds` in [config.py](../backend/app/config.py)). The gate stays. 0.3.4 uses 60 seconds.
16. **A long line of dashes or dots, or a dozen quoted names with hyphens, can stop the window** (found on 30 December, in all versions so far). Twenty dashes behind a word such as "need" or "add" take two seconds, thirty more than a minute. Eight of 321 search rules did that, with dashes, dots or quoted names. Ctrl+C ends it; leave the line out. Repaired in 0.3.4.
17. **Two small faults for the version after 0.3.3** (sixth review, both need a connected program):
    - Jobs that 0.3.2 wrote directly beside the steps of a request still count there: one called "security_reviewer" keeps a review away, one called "senior_architect" is taken for the plan. Only for requests that were begun in 0.3.2. To repair: leave out jobs in `security_flag.py` and `plan_changes.py`.
    - A change that you sent back can be submitted again unchanged, and looks like a new one. You still decide, but `/diff` does not say that you had refused it. To repair: refuse the same change, or say so.

    Both are repaired in 0.3.4.
18. **In 0.3.2 and 0.3.3, a yes on the ladder outlives a change of mind.** You answer "Free models" for a request that sounds private, and then mark the project `INTERNAL`, or answer "A senior" for the same words in another window. `/run` of the plan that is there already still sends your words and files of the project to the free model. Without a question, if the model has worked in this project before. This part needs `/strategy ladder`. Found by the fourth review of 0.3.4, and tried in all three versions on 30 December.

    **It is the same with a yes to photos, whatever the strategy.** You let a free model look at the photos of a request and stop it with Ctrl+C, or it is still looking. Then you mark the project `INTERNAL`. The other photos of that yes still go out. Found by the fifth review, and tried in 0.3.2 and 0.3.3. The third case is a yes for one model (`/run <model>`) after you had sent a change back for a hole: it outlives a later "A senior" for the same words.

    **Until 0.3.4 is installed:** after you have marked a project `INTERNAL`, plan the request anew (`/plan --new` and the request) before `/run`. Or mark it `CONFIDENTIAL`, which ends it at once. Both were tried in 0.3.2 and 0.3.3, for words and for photos: nothing went out, and with `/plan --new` AgentOS asked about the photos again. **`/replan` is not enough:** it takes the yes to photos along. In 0.3.4 one rule (`still_counts` in [private_work.py](../backend/app/security/private_work.py)) judges every yes that is kept, right before something is sent: the class of the project now, and the last answer.
19. **In 0.3.3 and older, some switches are not seen while a step is running** (sixth review of 0.3.4, tried in 0.3.2 and 0.3.3). AgentOS confirms the switch, and the step goes on to its end as before:
    - after `LOCAL_ONLY`, a free model still gets the next request of the run, with files of the project;
    - after `agentos policy set --no-show-pictures`, the other photos still go out;
    - after `SECRET` or `INTERNAL`, a web search that has begun still sends your question;
    - after `agentos models allow <provider> --withdraw` ("Blocked again") or `agentos disconnect`, a request that waits for its place still goes out, with files or a photo (seventh review; disconnecting tried in 0.3.2 and 0.3.3, blocking in 0.3.3);
    - after `agentos tasks cancel` or `pause`, small jobs of the step still go out (cancelling tried in 0.3.2 and 0.3.3). The ladder stops;
    - a web search of a step that is cancelled goes on to its end, with your words (eighth review, tried in 0.3.3);
    - if you cancel a whole request, its steps stay ready. The next `/run` does them all the same, with a senior or with a free model (found while repairing, tried in 0.3.2 and 0.3.3).

    And without any switch: **in a `PUBLIC` project a photo, or what was seen in it, can go to a second provider** that you have allowed since the question, although the question named only the first.

    **Until 0.3.4 is installed:** stop the run first (Ctrl+C), then switch. Allow no second provider for pictures while a request with photos is open. In 0.3.4 there is one last look right before each request (`_still_allowed` in [worker_pool.py](../backend/app/inference/worker_pool.py)): whether the model and the step are still allowed, and all that was looked at when the model was chosen. A web search asks before each company and each page. A cancelled request takes its open steps with it; a finished change still waits for your decision. The eighth review ran the repairs of points 18 and 19 again and found them good, except for a photo that waits for its place while you switch to `PLAN` or `READ_ONLY`. That, the search and the cancelled request are repaired since then, and the ninth review found them good.
20. **In 0.3.3 and older, damaged general settings count as if nobody had set anything.** If they had said `LOCAL_ONLY`, the next window sends to free models again (found while repairing, tried in 0.3.2 and 0.3.3). It needs a damaged file, which AgentOS names at the start of a window. In 0.3.4 nothing goes to a model on the internet until the settings can be read, and what is saved over them says `LOCAL_ONLY` until you say something else. `agentos policy show` says whether they can be read.
21. **In 0.3.3 and older, your "No" to a model holds only on the ladder** (eighth review of 0.3.4, tried in 0.3.2 and 0.3.3). AgentOS asks: "<model> does this alone. It gets your request, 2 files of the project ... Allow it for this project?" You say no, and nothing is sent. Your next question goes to the same model as a small job, with files of the project, and nobody asks. It needs a model that does whole tasks and small jobs. Of those that AgentOS recommends, that is `gemini-3.8-flash` alone.

    **Until 0.3.4 is installed:** block the provider (`agentos models allow gemini --withdraw`), or mark the project `CONFIDENTIAL`. In 0.3.4 the "No" holds for all work in this project: small jobs, photos, reviews and plans. Only two things ask or go anyway: `/run <model>` asks you again, and `agentos inference run <model> "<text>"` sends the text that you type for this very model.

    **The same with the question whether a model may work on one request** (ninth and tenth review, tried in 0.3.2 and 0.3.3). A senior names a security matter in its plan, then has no quota, and AgentOS tells you that `/run <model>` asks you about it. You say no. Later the senior works on, hands out a small job, and that goes to the model you refused, with your words and a file. That needs the same kind of model, and a senior that uses the tool for small jobs. **If you plan the request anew, it needs neither:** after `/replan` or `/plan --new`, free models get the words and files as if you had said nothing. Until 0.3.4 is installed, mark the project `CONFIDENTIAL` instead. In 0.3.4 such a "No" counts like the answer "a senior": for the whole request, in every window and in every new plan, until you say yes. A new plan of the same words asks "Who should do it?".

    **What belongs to such a request reached free models later** (eleventh review, tried in 0.3.3). You leave a request to a senior and send its change back with ordinary words. Your next question about the same file tells free models these words, as an open issue. In 0.3.4 everything that is told of older work is judged by where it comes from, and not only by its sound (`requests_left_to_seniors`): earlier wishes, reasons, findings of a review, notes of a senior, failed attempts, lessons. The last gate compares the finished message with them as well: six words in a row are enough to hold it back, unless you have said the same words in an ordinary request, in a decision or in a rule. If the refused request sounds private, such a decision keeps free models out of the whole project all the same, until you withdraw it; that is so in 0.3.3 as well. What a senior writes gives nothing free: it knows the refused request, and can quote it in a review of other work. Then this one line is left out.

    **What stays open:** AgentOS knows a refused request by its words. "Please ..." in front of it, or "... with tests" behind it, makes a new request, and nobody asks again. A decision that you accept goes to every model, also if a senior has suggested it while working on a refused request.

**Low:** private file names missed or held back needlessly (F-352, F-377); the file check takes 5 seconds with 20,000 files (F-381); "about 60 words" is not always measured (F-386); picture judgement (F-416); plain charts (F-276); repeated lines with Hindi text (F-252); a file named as a style example may be used as a name (F-280); Codex keeps MCP servers from your own settings (F-295); a removed rule can return in other words (F-333); a hint about another account (F-327); an unverified model setting (F-490); hidden repositories in ignored folders of a copy, so do not open the copies in an editor (F-497).

**The register as a whole:** 521 entries, 23 open, 1 accepted limit, 1 not to be fixed, 1 withdrawn. 167 are marked as verified, by a reviewer or by tests. **328 are repaired, most with a test, but not marked as verified.** F-327, F-341, F-350, F-379, F-383, F-406 and F-474 were looked up in the code of 0.3.3, the others were not.

**Limits by terms:** on a free plan people at the provider may read what is sent. For people in the EEA, Switzerland or the UK Google asks for its paid service, which `FREE_ONLY` rules out.

## 6. Roadmap

| | Step | Condition |
|---|---|---|
| 1 | Full tests of 0.3.3 | **Done** on 30 December, 14:18: 0 failed |
| 2 | Install 0.3.3 | **Left out:** the owner decided on 30 December to wait for 0.3.4. That one needs a yes of its own |
| 3 | Trial c1, second task (knitting), 30 December, 13:32 | **Done: the rule does not hold,** so c2 is not run |
| 4 | Trials o1 and o2, manager and local model | **Done** on 30 December: works in one of two tasks, saves nothing, so it is not built in |
| 5 | 13 new tasks with 0.3.3 and `free_first` | **Done** on 30 December: 10 of 13, the rule does not hold |
| 5a | 0.3.4: in doubt AgentOS shows the request and asks who should do it, and asks what should come out where no rule can tell a program from a text. A review that accepts, then full tests, then the measurement | **Done** on 31 December: accepted, tested, installed, 14 of 15 new tasks |
| 5b | 0.3.6: one question for each project, and none any more because a request sounds private. Takes the word rules out of the way of work, not the switches, classes and "no" | Decision of the owner of 30 December. An architecture check before, a review after it, full tests |
| 5c | AgentOS on Linux, and with it on Windows (in WSL 2) and in Docker. The parts that only a Mac has get a second form: the closed rooms (`sandbox-exec`), the Keychain, `sips` for photos, `vm_stat` for the memory, `open` | Word of the owner of 30 December: once 85% of the 15 new tasks (m1) are accepted. An architecture check before, because the closed rooms are the main protection. The same tests on Linux, and somebody with a Windows computer who tries it. A version for Windows without WSL is not planned: 11 more parts use locks that Windows does not have, and there is nothing like the closed rooms |
| 5c, state | 0.3.5, branch `linux`, 31 December. **Runs on both,** on computers of GitHub. Ubuntu 24.04 with Python 3.12: 7,005 tests ran, none failed, 217 are not for Linux or need an account. The first run there had 74 real failures. A real Windows 2025 with WSL 2: 17 checks of the one line for PowerShell, of `agentos` in PowerShell and in the command prompt, of a key locked by Windows, of a project with the line ends of Windows and without a name for Git, and of removal; and in WSL 264 tests of the closed rooms and of whole changes, among them a program of Windows that is started from inside. The Mac of GitHub showed a fault that the Mac of the owner could not show: Git of Homebrew did not work in the closed rooms. Not tried: a person at a Windows computer, a real model or Codex there, Windows 10. The condition is met (14 of 15). Two internal reviews by reading rejected the first draft. The security review: a check could read all of `~/.local`, with the data of AgentOS in it. The design review: Windows line ends stopped the free models, tests did not find the pytest of Ubuntu, results of programs were lost, no project could begin on `C:\`, a hook with a key crashed. All of it is repaired and has tests. The second look rejected it again: AgentOS itself could have removed files outside of the copy through a link that a program had laid; repaired, and accepted at the third look. The design was accepted for the Mac and Linux at the second look, for Windows but for one sentence about the name for Git, which is repaired. On the Mac the rules of the rooms are the same byte for byte | **Done** on 31 December: the full tests passed on all three systems, and the release tried its own install lines there |
| 5d | Trial: a small local model tries small jobs first, the tests of the project judge, and a free model on the internet comes only if it fails | Decision of the owner of 30 December: after the beta, on old practice tasks, built in only if it saves requests without losing right results. So far: 4 of 8 small functions right, 3 of the 4 wrong ones had passed their visible tests |
| 5e | **Public beta for the Mac.** `scripts/get.sh` installs with one line of curl. Tried on 31 December in an empty home folder with the real packages: 1 minute 43 seconds, then `agentos --version` and `doctor` ran. Since the release it has been tried from the real address too, on the Mac of the owner and on one of GitHub | Both conditions are met since 31 December, 15:23 (14 of 15). The owner then asked for a beta that runs on Windows as well, see 5c. **A fresh history:** the commits hold no key (only tests have texts that look like one, all made up), but old reports name the home folder of the owner, and each commit carries an address |
| 5f | **A senior reads the change at the end of the ladder, if the person wants it.** Today nobody but the person reads what a free model wrote there | Decision of the owner of 31 December: offered as a choice, not the default. Measured before it is recommended: the credit for each task, and how many of the planted and real faults it finds |
| 6 | One test file for all free providers, and a second provider with strong models | An account that the owner makes |
| 7 | Tests written from the request by another free model, to choose between versions | Has to beat the first version on paired tasks |
| 8 | Work divided among several free models | Only where it is measured to be faster or better |
| 9 | Comparison with Codex on new tasks, trials with single parts switched off | Codex credit from 18 January |
| 10 | Pilot: 5 to 10 real tasks | Chosen by the owner |
| 11 | Release measurement: 30 new tasks and the ten sealed ones, each twice, over several days | All gates pass. Then gate 7 with an outside sign-off |

Each step ends with a test, a review and a measurement. A trial that misses its rule is not built in.

**Credit on 30 December:** Codex at the owner's floor of 10%, renewed on 18 January. Antigravity 41%, floor 20%. Copilot none until January.

**What waits for the owner**

| | Decision |
|---|---|
| 2 | An account at a second provider with strong free models |
| 3 | Commit and push of everything since `f859440` |
| 4 | Accept gate 6 and the isolation gate, or name who does it from outside |
| 5 | Antigravity: own projects only (proposal), not at all, or in its own macOS account |
| 6 | Whether Codex may be used by a program on its plan. OpenAI's pages contradict each other |
| 7 | Five router rounds from 18 January for 25 to 35% of a month of Codex, or fewer tasks |
| 8 | One question in doubt about a file (F-353), one yes for all versions of a step (F-406) |
| 9 | Tasks for the pilot |
| 10 | Whether `free_first` becomes the default for `PUBLIC` projects, after step 5 |

**Parked:** a private cloud in Azure, since 27 December. Nothing was created or bought. Before a trial (at most $5) the isolation gate has to pass, and the subscription, two price questions and point 6 have to be settled. Limit: $25 a month, Central India, no other users.

## 7. Decisions of the owner that hold

| About | Rule | Since |
|---|---|---|
| Commit, push | Only with the owner's word, when the product is ready. AgentOS itself pushes nothing | 24 December |
| Installation | A yes before each one, after full tests and a review, with backup and way back | 27 December |
| Licence | Apache 2.0 | 31 December |
| Publishing 0.3.4 | Yes, as a release on GitHub with a fresh history, **if at least 13 of the 15 new tasks are accepted** | 31 December |
| Installing 0.3.4 | Yes, once a review has accepted it and the full tests have passed. Done | 30 December |
| The beta | It has to be sound, and run on the Mac and on Windows | 31 December |
| Money | `FREE_ONLY`: free plans and existing subscriptions, no paid fallback | 22 December |
| Senior credit | Stop at 10% left with Codex, 20% with Antigravity | 29 December |
| Accounts | Never switched to get around a limit | 24 December |
| Yes before a senior | AgentOS names the agent and the cost. The yes holds for this agent and this request | 27 December |
| Who manages | Codex, Antigravity or Copilot, never a small free model | 29 December |
| Who works | Free models as far as they are good enough. Evidence decides, so "free models do all execution" (25 December) no longer holds without exception | 26 December |
| Each merge | A person decides, on the exact change. A yes for a program or check holds for one version | 21 December |
| Privacy | No free model on the internet gets a project before the person has named its class. Access, secrets and personal data stay away from them | 27 December |
| Free models and data | **Once per project** (from 0.3.5): whoever lets free models read a project has allowed that requests and files of it go to the providers that they have allowed. No further question because a request sounds private. What stays: nobody who was not allowed gets anything, a "no" holds at once, and keys and private files stay here. Replaces the second half of the line above | 30 December |
| What blocks a release | Data for somebody who was not allowed, or after a clear "no" in ordinary use, keys, private files. Not: data for an allowed model in a project that was opened | 30 December |
| Free models | Allowed one by one for 30 days. Approval ends if the key changes or a cost appears | 22 December |
| Pictures, browser, files | Pictures and photos yes, never to Gemini. Browser for research and reading. Moving files always asks. No sign-in, forms, purchases or deleting | 24 December |
| Kind of work | Any that ends in files, not only code | 23 December |
| Reviewer | Codex is out of credit as reviewer. Internal agents stand in, and no record may call that a Codex acceptance | 22 December |
| Tests | No threshold changes after a result. Every run counts, also a failed one. Live tests only on throwaway projects | 27 December |
| Sealed tasks | Ten tasks stay closed until the release measurement and can be opened once. The developer reads neither checks nor solutions | 27 December |

Rules for work on the code: `CLAUDE.md` in the folder of the developer.

## 8. Short history

| Stage | Date, December 2026 | What it brought | Verdict, and by whom |
|---|---|---|---|
| Milestones 0 to 10, then senior agents | 19 to 20 | Command line, database, separate copies, approvals, free models, terminal; Codex, Antigravity, Copilot, Keychain | "Complete", by the developer itself |
| Audit in five roles | 20 | 95 findings (11 critical, 41 high) in 26 themes | **Not ready,** five AI auditors |
| Stages 0, 1, 2 | 21 | Approved commands, access tokens, one database, state outside of projects | Approved, Codex Reviewer (451, 491, 523 tests) |
| Gate 2, audit log (`G1-11`), gate 3 | 21 to 22 | Packaging, backup, log that cannot be changed, recovery | Approved, Codex Reviewer (541, 552, 586 tests). **Its last acceptance** |
| Stages 3, 4, gate 6 without live agents | 22 | Routing, checked answers, new terminal; 2,159 tests | Accepted internally after several refusals. Gate 6 waits for the owner |
| Gate 7 rounds, tree for any task | 23 to 24 | First real changes, texts, reports, video | Internal, with conditions |
| AgentOS 2.0, phases 0 to 6 | 24 to 25 | Lessons, quotas, pictures, browser, moving files | Internal |
| 0.2.0 | 26 | Shared memory, undo, recovery, installer | **NO-GO** after 70 trials, by the developer |
| Router, isolation | 26 | Choice before the work, closed rooms for agents | Router **not accepted**; isolation not passed yet |
| Ladder | 27 | One strong free model first | Accepted internally with changes, after a rejection |
| Privacy repair of 0.2.0 | 27 | Classes for projects | Accepted internally at the fourth look, installed. One outdated test had failed and was corrected |
| 0.3.0 | 28 | Ladder, yes before a senior, isolation | **NO-GO** (17 of 20), by the developer |
| 0.3.1, 0.3.2 | 29 | Requests counted; reported holes stay away from free models | Accepted internally, installed |
| 0.3.3 | 30 | `free_first`; labels and list marks no longer hide a hole; a job of an agent never speaks for the person | Accepted internally, full tests passed, not installed |
| 0.3.4 | 31 | In doubt it asks; a "no" holds for every kind of work and every later plan | Accepted internally at the twelfth look, installed. 14 of 15 new tasks |
| 0.3.5 | 31 | Linux and Windows; edits keep the line ends of Windows; Git of Homebrew works in the closed rooms | Security accepted internally at the third look. The design accepted for the Mac and Linux at the second, for Windows but for one point, repaired since. First public beta |

What changed for users in each version: [CHANGELOG.md](../CHANGELOG.md).

## 9. Where the raw files lie

| What | Where |
|---|---|
| Full test runs (JUnit), official reports, probes of the reviewers | `~/agentos-live/hardening-m2` |
| Unseen tasks: windows, requests, files, chain of records | `~/agentos-live/bench/runs/unseen` |
| Trials with a manager, and their rules | `~/agentos-live/bench`: `team.jsonl`, `tickets.jsonl`, `notes/tickets.txt` |
| Whole tasks by free models | `~/agentos-live/bench/free_solo.jsonl` |
| 70 trials of 26 December | [evaluation/data](evaluation/data/) |
| Reviews, full text | `~/agentos-live/evidence/reviews` |
| Live run with a senior | `~/agentos-live/evidence/live-yes-0.3.2` |
| Versions that ran, backups | `~/agentos-live/versions`, `~/agentos-live/backups` |
| The 243 old documents, with the defect register and all stage reports | `~/agentos-live/backups/docs-before-merge-20261230-0144` |

**Main sources of the numbers,** by their names in that backup: `PROOF_UNTIL_0.3.2` (sections 1, 3, 4), `RELEASE_GATES_2026-12-27` and `VERDICT_0.3.0_2026-12-28` (section 2), `ACCEPTANCE_CRITERIA` (rule for a proof), `ROOT_CAUSE_MANAGER_2026-12-29`, `EXPERIMENTS`, `TREE_AGAINST_ONE_SENIOR`, `K_TREE_REPORT`, `BENCHMARK_RESULTS`, `SAMPLE_PROJECTS` and `EVIDENCE` (section 4), `FIXES_TO_PERFORM` and `GATE_REPORT` (section 5), `DECISION_LOG`, `DECISION_REGISTER` and `ROADMAP_LEDGER` (sections 6 to 8). The night of 30 December (l1, l2, o1, 0.3.3, credit): notes of the developer.

Hidden tests and solutions in `~/agentos-live/bench-*` stay closed to developers.

## 10. Gates 1 to 7, word for word

The text of 21 December, unchanged, but for two things: the lines that name entries of the old defect register are left out, and so is the table that only repeats which entry belongs to which check. Where it names `PRODUCTION_GAP_REGISTER.md`, the open points of [section 5](#5-known-faults-and-open-points) and the register in the [backup](#9-where-the-raw-files-lie) count today, and for `docs/cli/` the [user guide](USER_GUIDE.md). Nobody but the owner changes a condition.

**Evaluation Rule:** Every criterion uses an objective binary **PASS / FAIL** condition backed by repeatable automated or recorded live evidence. Partial passes, source-string assertions, and mocked-out failure paths do **not** satisfy a gate.

### Gate 1 — Security and Execution Safety

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G1-01` | Untrusted verification config (Decision 5) | Default **DENY**. A **distinct pre-execution verification-command approval** (separate from mutation permission and merge approval) binds to canonical repo root, config `SHA-256`, exact executable + argv list, permitted cwd, explicit command scopes, and expiry/revocation. Config changes invalidate prior approval. Execution uses argv list (no shell), sanitized env (no provider keys/unrelated creds), timeout & output-size limits, redacted stdout/stderr, `PYTHONDONTWRITEBYTECODE=1`, and emits an explicit warning that native macOS execution runs with user OS privileges (**not** OS sandboxing). | Any command runs without valid hash-bound approval, reuses merge approval, uses shell interpolation, inherits provider creds, skips limits/redaction, or claims env sanitization is an OS sandbox. | Automated integration test |
| `G1-02` | `READ_ONLY` & `PLAN` enforcement | Negative tests across Codex SDK, Antigravity ACP, and Copilot ACP confirm file writes and shell commands are blocked when mode is `READ_ONLY` or `PLAN`. | Any adapter modifies a file or executes shell commands in `READ_ONLY`/`PLAN`. | Live negative E2E test (disposable repo) |
| `G1-03` | `ASK` mode confirmation | Mutating actions in `ASK` mode pause and invoke `approval_resolver`; denying aborts without modifying files; allowing executes only the approved action. | Mutation proceeds without interactive/explicit approval callback. | Automated integration + E2E test |
| `G1-04` | MCP cryptographic capability-token auth (Decision 4) | **Cryptographic capability-token validation is mandatory.** Per-client, project-scoped token secrets live in macOS Keychain; MCP config contains only a non-secret credential reference resolved at stdio server launch (fail closed on Keychain/resolution error). Authorization binds to client ID, `project_id`, scopes, expiry, and revocation. Missing, invalid, expired, or revoked tokens are rejected. Self-asserted `caller_session_id` is attribution/context metadata only and **must never authorize a request**. Tokens are never logged or passed in CLI args. Oversized `stdio` lines return JSON-RPC error without OOM. | Any tool executes using `caller_session_id` alone, with a missing/invalid/expired/revoked token, with Keychain failure, or leaks a token in logs/CLI args/config. | Automated stdio MCP test |
| `G1-05` | Cross-project denial | MCP/CLI session scoped to Project A attempting to read/write/query Project B returns denial. | Any Project B row, file, or memory content is returned. | Automated multi-project test |
| `G1-06` | ACP credential isolation | Subprocess env inspection proves Antigravity never receives `COPILOT_*`/`GH_TOKEN`/`GITHUB_TOKEN`; Copilot never receives OpenAI/Gemini/Groq keys; verification never receives any provider key. | Any cross-provider or unrelated secret var present in child env. | Automated unit/integration test |
| `G1-07` | Sensitive file read/write protection | `get_memory`, `search_project_files`, `list_directory`, and `ContextManager` block `.env`, `*.pem`, `*.key`, `id_rsa`, `credentials.json`, `*.db`, and symlink escapes. `MemoryCoordinator` writes only inside approved project memory dir (rejects `AGENTS.md`, `.git/hooks/*`, source files). | Any secret file read/listed or outside-memory file written. | Automated security unit/integration suite |
| `G1-08` | Fail-closed file ownership | `FileOwnership.is_write_authorized()` returns `False` when zero claims exist or claims are expired; `*` does not cross `/` (only `**` matches nested segments). | Empty/expired claims allow writes or `a/*.py` matches `a/b/c.py`. | Automated unit test |
| `G1-09` | Safe Git checkpointing | Selective staging excludes `.env*`, `*.pem`, `*.key`, `__pycache__/`, `*.pyc`, `*.db`, and `.agentos/`; secret scanner blocks staged matches before commit. | Any secret, bytecode, or AgentOS artifact enters checkpoint commit. | Automated Git repo test |
| `G1-10` | Shared secret redaction | `SecretRedactor` masks API keys, Bearer tokens, PEM blocks, GitHub/AWS/Slack/JWT tokens, and URL userinfo across logs, errors, prompts, diffs, and tool audits. | Any test secret fixture appears unredacted in emitted output/log. | Automated corpus test |
| `G1-11` | Audit-log integrity & policy separation | `UPDATE`/`DELETE` on `audit_logs` fails via SQLite trigger; `routing_mode` & `permission_mode` reside in `PolicyConfig` (inserting fake `routing_mode_changed` into `audit_logs` has zero effect); `PermissionGuard.set_mode()` allows only allowlisted human/CLI actors. | `audit_logs` row mutated/deleted, policy changed via `audit_logs`, or `"inference_worker"` alters mode. | Automated DB trigger & policy test |
| `G1-12` | SSRF, fetch cap, prompt injection & local perms | `PageRetriever.fetch()` pins resolved IP, blocks `100.64.0.0/10` & zone IDs, enforces streaming byte cap, and quarantines untrusted HTML/injection text. DB/backup/config files have mode `0600`; dirs have `0700`. | Any forbidden IP/zone ID connects, unbounded body loads into RAM, or DB created `0644`. | Automated unit/integration test |
| `G1-13` | Protected merge `Approval` re-check | `--allow-protected` fails closed unless a valid, unexpired, diff-hash-matched `Approval` row exists in SQLite. | Flag bypasses missing/mismatched `Approval` record. | Automated integration test |

### Gate 2 — Database and Packaging

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G2-01` | One canonical DB across CWDs & explicit legacy import (Decision 1) | Invoking `agentos` from repo root, `backend/`, and `/tmp` resolves to the exact same `~/Library/Application Support/AgentOS/agentos.db` (or `AGENTOS_HOME/agentos.db`). `agentos setup` detects/explains legacy DBs (root and backend) without mutating them; `agentos db import --source <path>` creates & verifies a backup, leaves the source untouched, detects duplicate project IDs/conflicts, reports unimportable records, and never auto-combines divergent SQLite DBs. | Any secondary `agentos.db` created in CWD, or any silent import/merge/replace/delete of legacy DBs. | Automated multi-CWD & import CLI test |
| `G2-02` | Clean Alembic offline & online migrations | `alembic upgrade head --sql` succeeds with exit 0; online upgrade from empty DB and from `a7b5c2d4e608` succeeds; zero runtime `create_all()` calls exist. | Offline `--sql` errors or runtime invokes `Base.metadata.create_all()`. | Automated migration test |
| `G2-03` | Fresh wheel installation (incl. `prompt_toolkit` core) | Wheel built from source bundles `alembic/` & `alembic.ini`, declares **`prompt_toolkit` as a core CLI dependency** (Decision 3), and installs cleanly into a brand-new Python 3.13 venv **outside** `~/Desktop` (no editable `.pth`, no manual patching, no `pip install -e` hints). | Missing migrations, missing `prompt_toolkit`, failed import from unrelated CWD, or manual patch needed. | Clean-room macOS install test |
| `G2-04` | Dependency & supply-chain integrity | `pip check` exits 0 in the fresh venv; hash-verified lockfile exists; zero critical/high `pip-audit` CVEs (or documented accepted exception). | `pip check` fails or version pins drift (e.g. `pytest 9.2.0` vs `<9`). | Automated CLI check |
| `G2-05` | Backup & restore round trip | `agentos db backup` creates a `0600` online snapshot passing `PRAGMA integrity_check`; `agentos db restore` restores exact table & row counts into a fresh DB. | Missing snapshot, `integrity_check != ok`, or row mismatch. | Automated round-trip test |
| `G2-06` | Restrictive DB & app-data permissions | App-data dirs are `0700`; `agentos.db`, WAL/SHM, backups, logs, and `config.toml` are `0600`. | Any world/group-readable bit set on DB, backup, or config. | Automated stat check |
| `G2-07` | Upgrade & rollback verification | Upgrading a copy of a prior-revision DB auto-snapshots first, migrates cleanly to `head`, and rolling back via `agentos db restore` returns to working prior state. | Upgrade mutates DB without snapshot or rollback fails to reopen. | Automated upgrade/rollback test |

### Gate 3 — Runtime Reliability

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G3-01` | Concurrent DB isolation | Async stress test with 10+ concurrent tasks executing reads/writes via `session_scope()` completes with zero `InvalidRequestError`, deadlocks, or lost updates. | Any shared-session exception or lost row. | Automated concurrency stress test |
| `G3-02` | DAG dependency & cancellation order | Tasks execute strictly after dependencies complete; cancelling one running task cancels only that task/dependents without swallowing `CancelledError` or freezing the loop. | Dependent runs early, cancel test is a no-op, or `BaseException` swallowed. | Automated DAG test |
| `G3-03` | `/resume` & restart recovery | Restarting AgentOS preserves exact worker IDs (`W-...`), provider category (`coding_agent` vs `inference`), marks orphaned `RUNNING` tasks `INTERRUPTED`, and `/resume <session-id>` succeeds end-to-end. | Worker ID mutates, Ollama misclassified as coding agent, or `/resume` throws. | Automated + disposable E2E test |
| `G3-04` | Clean target repo (no generated `.agentos/` state — Decision 2) | All generated AgentOS runtime state (Markdown memory projections, LadybugDB graphs, context caches, session-derived internal state, worktree metadata, agent-generated internal history) resides under `~/Library/Application Support/AgentOS/projects/<project_id>/`. User-authored files (e.g., `AGENTS.md`) remain user-managed and unmodified unless explicitly approved. Running a full workflow leaves `git status --porcelain` clean after merge. | Target repo contains AgentOS-generated `.agentos/` or silently modified memory files. | Automated E2E workflow test |
| `G3-05` | Merge retry & task completion | Dirty-tree pre-flight failure enters retryable `PREFLIGHT_FAILED` (can retry cleanly after cleanup); applied merge transitions task `VERIFYING` → `COMPLETED`. | Proposal trapped in terminal `MERGE_FAILED` or merged task stuck in `VERIFYING`. | Automated merge lifecycle test |
| `G3-06` | Worktree cleanup & root guard | After merge/cancel/GC, stale worktrees are removed via `git worktree remove`/`prune`; `rmtree` refuses paths outside the canonical worktree root. | Worktrees leak on disk or branch recreation fails. | Automated worktree GC test |
| `G3-07` | Accurate 8 GB Mac memory probe & backpressure | `SystemResourceProbe` parses `vm_stat` page size dynamically (tested on 4 KB & 16 KB fixtures), sums reclaimable pages asynchronously, uses single-use locked leases (no double-release), and waits/reports explicitly on backpressure. | Hardcoded 16 KB, counts only `Pages free:`, blocks event loop, or exits silently. | Unit fixture + live `vm_stat` check |
| `G3-08` | Outbox, locks & message reliability | `MemoryCoordinator` commits outbox atomically with domain write (never silent drop when `graph_store=None`, idempotent replay); `WorkspaceLockManager` never commits caller txn; `MessageService.deliver()` claims atomically. | Dropped outbox event, duplicate projection, or premature caller commit. | Automated integration tests |
| `G3-09` | Structured logs & `logs --follow` | Rotating redacted JSONL logs written to `logs/agentos.jsonl` (`0600`); `agentos logs --follow` streams live entries cleanly. | No log file created, stubbed `--follow`, or unredacted secret in log. | Automated CLI/file test |

### Gate 4 — AI/ML and Agent Quality

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G4-01` | Truthful capability declarations | Capability registry matches verified adapter behavior; hosted adapters omit `tools` when `tool_calling` is `None`/`False`; contradictory flags removed. | `tools` forwarded to unverified model or unprobed capability marked `True`. | Automated contract test |
| `G4-02` | Evidence-based output validation | `WorkerOutputValidator` rejects empty, off-topic, or schema-invalid outputs and triggers escalation (`"security_implementation"` included). | Trivial length/substring heuristic passes invalid output. | Automated validator suite |
| `G4-03` | Evidence-based verification results | `skip_execution=True` / `run_verification=False` reports `SKIPPED` (never `all_passed: True`); invalid verification config raises explicit error instead of silent pass. | Unexecuted verification reports `all_passed: True`. | Automated unit test |
| `G4-04` | Token usage accounting | Senior & inference runs persist `usage_json` accurately using `ProviderUsage` model serialization; Codex never labels `None` as `OBSERVED`. | `usage_json == {}` when usage returned, or `None` labeled `OBSERVED`. | Automated + live provider check |
| `G4-05` | Context budgeting & escalation | Conservative token estimator enforces budgets across the *full* prompt (not just `supplied_context`); `NoEligibleModelError(escalate_to_coding_agent=True)` sets child `BLOCKED` with `needs_senior_escalation=True`; `MAXIMUM` requires explicit opt-in. | Prompt overflows budget silently or escalation signal dropped. | Automated delegation test |
| `G4-06` | Intent routing & `FREE_ONLY` invariant | Word-boundary routing classifies `prefix`, `author`, `dockerize`, and `Security fix` accurately (security precedes bug/feature); `FREE_ONLY` blocks all paid/unknown-cost models. | Substring false positive bypasses security workflow or paid model selected. | Automated routing test matrix |

### Gate 5 — Product and Usability

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G5-01` | Understandable first-run setup | `agentos setup` + `agentos doctor` diagnose venv/iCloud/DB/Keychain/providers/memory clearly and guide users without requiring manual `.env`/YAML edits. | Cryptic tracebacks or stale `pip install -e` hints appear. | Clean-room user walkthrough |
| `G5-02` | Honest real vs mock execution | `agentos run` never silently uses mock provider; requires explicit `--mock` flag and prefixes mock output with `[MOCK]`. | Unconfigured run prints simulated success without `[MOCK]`. | Automated CLI test |
| `G5-03` | Interactive PTY & piped execution | Real PTY test passes launch, arrow-key editing, history, tab completion, multiline input (no buffer loss on `EOFError`), 80-col resize, and clean piped non-TTY execution (`agentos connect` respects `is_terminal`). | Raw `input()` defects, garbled 80-col tables, or hung non-TTY prompt. | Live PTY + piped E2E test |
| `G5-04` | Progress, streaming & recoverable errors | Long turns display live spinner/elapsed timer/events; `Ctrl+C` cancels cleanly and updates DB session (no orphaned `RUNNING` rows, no raw tracebacks); `/diff` escapes Rich markup. | Silent freeze during coding turn, orphaned session on `Ctrl+C`, or Rich markup crash. | Automated + live PTY test |
| `G5-05` | Command, help & doc parity | `/apply` appears in `/help` with order-independent `--allow-protected`; zero empty-arg `Unknown command` bugs; short/full IDs work consistently; `README.md`, `Makefile`, and `docs/cli/` match actual commands. | Any command missing from `/help`, broken flag order, or stale doc command. | Automated parser + doc audit test |
| `G5-06` | Regression suite integrity | Zero `inspect.getsource()` tests masking runtime calls; test DB fixture matches prod PRAGMAs; all Phase 5 defect regressions covered by behavior tests; `NO_COLOR=1` preserves readable text legends. | Fake/weak test assertions masking broken paths. | Automated test-suite audit |

### Gate 6 — Full-System Acceptance (Entry to Controlled Sample-Project Evaluation)

> **Purpose:** Gate 6 marks **Implementation Complete**. Controlled sample-project evaluation **may not begin** until every Gate 6 condition passes. Gate 6 remains strictly distinct from **Gate 7**.

1. **All P0 and P1 release checks must pass:** Every applicable P0 and P1 criterion across **Gates 1–5** (`G1-01..G1-13`, `G2-01..G2-07`, `G3-01..G3-09`, and all bound P0/P1 checks) is `PASS`.
2. **All Gate 4 and Gate 5 requirements pass:** `G4-01..G4-06` and `G5-01..G5-06` pass on the clean-room Python 3.13 wheel installation, including live checks when explicitly specified (e.g., live PTY test for `G5-03`/`G5-04`, live usage check for `G4-04`).
3. **Full regression suite and clean-room installation green:** Ruff clean + full `pytest` suite green (zero skipped-masking regression tests) inside a clean non-iCloud venv with `pip check` exit `0` and `prompt_toolkit` installed as a core dependency.
4. **Zero open P0 or P1 findings** in `PRODUCTION_GAP_REGISTER.md` (with evidence links recorded per item).
5. **External review authorization** explicitly approving transition to the controlled sample-project evaluation programme.

### Gate 7 — Local Production Readiness (Final Product Gate)

> **Purpose:** Gate 7 is **distinct from Gate 6** and determines whether AgentOS can be declared a complete, locally production-ready native macOS product.

1. **Gate 6 passed** in full.
2. **Controlled sample-project evaluation passed** on ≥2 real disposable repositories (including multi-file feature implementation, bug fix, and security-tagged task) using a clean-room wheel installation with real coding agent execution, bounded real local inference delegation, verification evidence, approval-gated merge, clean target-repo `git status`, worktree GC, and restart/`/resume`.
3. **Zero open `BLOCKER`, `CRITICAL`, P0, or P1 defects** across security, DB/packaging, reliability, AI/ML, and UX.
4. **All Gate 1–5 live checks verified** (including live negative `READ_ONLY`/`PLAN` tests across configured coding agents, real PTY test, live `vm_stat` headroom under active workload, and backup/restore/upgrade/rollback round trip).
5. **Deferred scope non-blocking:** Docker, remote deployment, cloud orchestration, web dashboard, paid provider fallback, and unbounded concurrent local coding remain cleanly excluded with zero runtime dependency.
6. **External reviewer approval** confirming evidence completeness before updating product status to `LOCALLY PRODUCTION READY`.
