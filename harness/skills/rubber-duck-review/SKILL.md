---
name: rubber-duck-review
description: >-
  Run a cross-model critique workflow by spawning a single-use, zero-context
  rubber-duck critic on a different model family to review a plan, design,
  diff, or test set. Use when the user asks for a "rubber duck", "second
  opinion", or "critique this", runs /rubber-duck-review, or reaches a
  checkpoint (after planning, mid-implementation, after tests, or after two
  failed attempts). DO NOT use for small, well-understood edits.
compatibility: >-
  Requires Antigravity or Jetski with the swarm tool and the persona file
  ~/.gemini/config/agents/rubber-duck.md.
---

# Rubber-duck review (cross-model, zero-context critic)

The critic is a single-use swarm worker pinned to a model from a different
family than the model that wrote the work under review. It starts with an
empty context window, reads only what it can find on disk, posts one critique,
and is killed. It never sees this conversation, your reasoning, or an earlier
critic's reply. Its value comes from what it does not know: an auditor that
catches unstated assumptions has to arrive without them. This skill is the
user's standing instruction to pin the critic's model, which satisfies the
swarm rule "pick another model only when the user asks".

Before starting, verify that `swarm` is in your tool list (there is no
`invoke_subagent` fallback) and that `read_file` can open
`<home>/.gemini/config/agents/rubber-duck.md`, where `<home>` is the resolved
absolute home directory (`read_file` does not expand `~`). If either check
fails, tell the user and skip the review.

The workflow has four steps, and §0 applies to all of them:

1. Pick the critic model from the family that did not write the target (§1).
2. Put the review target and the user's request on disk (§2).
3. Spawn one critic from the brief template and end your turn (§3).
4. Read the critique, check the critic's model, kill the critic, act (§4).

## 0. The no-context rule

The critic receives three things at most: the persona file, the review
target, and (optionally) the user's own words. Everything else is bias.

Never put in the brief, in a follow-up post, or in a file written for the
critic:

- what the change is trying to achieve, in your words
- why you chose this approach, or which alternatives you rejected
- what you want checked, or where you think the risk is
- your theory of a bug, or a narrative of what you tried
- a summary of the diff, the plan, or an earlier critique
- `#seq` references to board posts
- the plan or design artifact, at any checkpoint after the plan review

Never pass `fork` to `add`. Never reuse a critic for a second review.

The user's words are allowed because the critic needs to know what was asked
to judge whether the work does it; it does not need to know what you think
about it. Copy only the user message(s) that state the task's requirements or
constraints, verbatim, with nothing from you around them. Skip replies to your
own proposals ("go with B", "review that") — they carry your framing. If the
user asks for the strictest audit, omit this too and pass paths only.

## 1. Pick the critic model

Pick by who wrote the review target.

| The review target was written by | Critic model | Fallback |
| :--- | :--- | :--- |
| A Gemini model: a `swe` worker, another Gemini worker or subagent, or you in a Gemini session | `opus-5.5-high` | `fable-5.2-high` |
| A Claude model: you in a Claude session, or a Claude worker | `gemini-4-neon-high` | `hydrogen-l-tf-xhigh` |

Find the author first:

- A swarm worker ran on the `model` in the `added` result of its `add` call;
  `swarm{action:"status"}` lists each worker with its model.
- An `invoke_subagent` worker or a `run_workflow` `agent()` call ran on Gemini
  when you passed `pro`, `flash` or `flash_lite`, and on your own model when
  you passed `inherit` or nothing.
- Files you edited yourself are yours. Read your own model from the
  `coordinator` row of `swarm{action:"status"}` (for example
  `claude-opus-5-5-high`). IDs containing `claude`, `opus` or `fable` are
  Claude; IDs containing `gemini`, `neon` or `hydrogen` are Gemini. If
  `status` shows no coordinator model, use a `[quota]` system message, then
  your tool declarations (`default_api:` prefixes mean Gemini, unprefixed
  tools mean Claude). Ignore the Antigravity/Jetski product persona.
- Model switched mid-conversation: each edit belongs to the model that was
  active when you made it. If both families edited the target, pick the
  critic opposite to the family that made the most recent edits, and tell the
  user that part of the work shares the critic's family.
- Mixed target: the author of the code (source, tests, IaC, scripts) decides.
- Nothing in this session wrote it (the user's own files, code that predates
  the session): treat it as yours.

Never pin the critic to the author's family: a different set of blind spots is
the whole point. If `add` rejects the critic's ID, use the fallback. If both
hardcoded IDs are rejected (for example after a model version bump), call
`swarm{action:"models", all:true}` and pick an available model from the
opposite family.
If `swarm{action:"models"}` shows the critic at 0% quota, switch to the
fallback only when it draws on another pool: Neon and Hydrogen have separate
pools, while Opus and Fable share one. If no opposite-family model with quota
remains, tell the user and skip the review.

## 2. Put the target on disk

The critic reads files; it cannot read your head.

- **Plan or design (`duck-plan` only):** the plan artifact path only. Because
  the critic shares your working tree (`workspace:"inherit"`), point it at the
  plan artifact rather than the repo.
- **Code change in a git checkout:** nothing to prepare; give the repo path.
  The critic runs `git status -uall` and `git diff HEAD` itself and reads any
  untracked files `git status` lists (`-uall` lists files inside untracked
  folders one by one). If a plan or design file lives inside the repo,
  exclude it in the Review line of the brief with git's top-of-repo exclude
  magic and a path relative to the repo root:
  `git status -uall -- . ':!/<repo-relative plan path>'` and
  `git diff HEAD -- . ':!/<repo-relative plan path>'`. Absolute paths and
  paths relative to the current directory in `':!...'` fail silently and
  leave the plan in the output. If the change is already committed, give the
  revision instead (`git show <rev>`, or `jj diff -r <change>`).
- **Code change outside git:** the absolute paths of the changed files.
- **Tests:** the test file paths plus the paths of the code under test. Not
  the plan.
- **Stuck after two failed attempts:** write the exact command and its full
  output to `<scratch>/duck-stuck-output.txt`. Pass that path and the change.
  Not your diagnosis, not the plan.
- **User's request (see §0):** write the requirement-bearing user message(s)
  verbatim to `<scratch>/user-request.md`. Nothing else goes in that file.

`<scratch>` is this conversation's scratch directory under `brain/`. The
critic runs in its own conversation, so its shell sandbox cannot reach your
`brain/` directory at all; its `read_file` can, but only for exact file paths.
Pass exact file paths for anything under `brain/` and instruct the critic to
use `read_file` there (the brief template does).

## 3. Spawn one critic per review

```
swarm{action:"add", name:"duck-<checkpoint>", model:"<critic>", workspace:"inherit",
      brief:"You are the rubber-duck critic. Read
      <home>/.gemini/config/agents/rubber-duck.md and follow it as your
      persona and rules. You have no history with this task and must not
      acquire any: do not call read_board, and act only on this brief. Never
      edit files or run commands that change anything. Do not call swarm; when
      a [quota] message arrives, keep working on the model you were given. Do
      not load language style or best-practice skills; rubber-duck.md's 'What
      to Avoid' wins.
      For any path under .../brain/, use read_file (your shell cannot reach it).
      Review: <exact file paths, or 'the changes in <repo path>: run git status
      -uall and git diff HEAD, and read any untracked files git status lists'>.
      [User request, verbatim: <scratch>/user-request.md]
      Post ONE reply to @coordinator with the sections Blocking / Non-blocking
      / Suggestions (issue, impact, fix for each) or 'No blocking issues
      found'. Then stop."}
```

Replace `<home>` with the same absolute home path as in the pre-flight check.
Omit the bracketed `User request` line when you did not create
`user-request.md` (remove the brackets when you include it).

Keep every sentence of the brief, even ones that look redundant. The critic
inherits your tool set and the user's global rules, so a rule that loads
style skills on "review" can still fire, and only the brief stops it from
calling `read_board`, editing files, or switching models. Nothing enforces
those limits mechanically.

Name `<checkpoint>` after the review moment: `duck-plan`, `duck-impl`,
`duck-tests`, or `duck-stuck`. Killed names cannot be reused, so a second
review at the same checkpoint is `duck-plan-2`.

Check the `model` in the `added` result. If it is in the author's family, kill
that critic and retry once under the next name (`duck-<checkpoint>-2`) on the
fallback model (if `add` rejects it, on an opposite-family model from
`swarm{action:"models", all:true}`). If `add` still pins the author's family,
kill the critic, tell the user, and skip the review.

If `schedule` is in your tool list, set one timer as a watchdog (for example
`DurationSeconds:900`, `TimerCondition:"any"`): a critic that crashes or runs
out of quota never posts, so nothing else would wake you. Any incoming
message, including the critic's post, cancels the timer, so you never cancel
it yourself. Then end your turn. The worker starts on the brief immediately
and its reply (an `@coordinator` post) wakes you. `post_message`,
`read_board` and `swarm_wait` appear on that next turn, not on the turn that
runs `add`.

Spawn only the single critic worker using the commands in this skill; skip
loading the `swarm` skill and skip title, narrator, and monitor.

## 4. Read the critique, kill the critic, act

Call `read_board` and `swarm{action:"status"}` together. Pass `since` as the
last seq you saw; on your first read in this conversation, omit `since` so
`read_board` returns the most recent messages (with `since`, it returns the
oldest messages after it, 20 at most). Then branch on the results, and run
every `kill` in a later turn than `status`, because a parallel `kill` can race
ahead of it:

- **Valid critique:** the reply has the `Blocking / Non-blocking /
  Suggestions` sections or says `No blocking issues found`, and `status`
  shows the critic on an opposite-family model. Kill the critic
  (`swarm{action:"kill", name:"duck-<checkpoint>"}`) and act on the critique
  as described below.
- **Wrong family:** `status` shows the critic on a model from the author's
  family (a worker can switch its own model). Kill it, discard the critique,
  and treat it as a failed critic.
- **Invalid or missing reply:** the reply is neither valid form, or the
  watchdog fired and `status` shows the critic `waiting` or `stopped` with no
  critique. Kill it and treat it as a failed critic.
- **Still working:** the watchdog fired and `status` shows the critic
  `working` (a slow review, or a command waiting on an approval prompt). Set
  one more watchdog timer and end your turn. If it fires again with no
  critique, kill the critic and treat it as a failed critic.

A failed critic gets at most one replacement. Before spawning it, call
`swarm{action:"models"}` and apply the quota rule in §1: if the fallback
shares an exhausted pool with the failed model, tell the user and skip the
review. Otherwise spawn the replacement under the next name on the fallback
model, with a new watchdog. If the replacement also fails, tell the user and
skip the review.

Once killed, the critic is finished. A follow-up question would go to a
reviewer that has now read its own first answer; if you need a second opinion
on the same checkpoint, spawn a new one.

Fix Blocking issues before continuing, decide on Non-blocking ones, note
Suggestions. Summarize what the critique found and what you changed in one or
two sentences instead of pasting the critique. The critic advises; you and the
user decide.
