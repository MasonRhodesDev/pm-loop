# pm-loop

Event-driven, script-first PM loop for GitHub repos worked by Claude Code agents. A Claude Code plugin.

- `pm` CLI: poll/queue, board, next, classify, review-needed, premerge, merge, status-entry, record, factcheck, watch, brief, run, ledger, llm, git-env
- skills: `/pm-loop` (one interactive tick), `/pm-loop-board`, `/pm-loop-tune`
- agents: `dev-lane`, `reviewer-light`, `reviewer-adversarial`, `spike` (model/effort/turn caps; no nested agents)
- hooks: lane guard (no sub-agents, no background jobs, no CI polling, no changes outside the lane's own worktree, no push before the checks of its area, only shipping after the time limit), worktree cleanup, time report of an ended lane, per-role tool-call cap, stall check
- MCP server `gh-bot`: every GitHub write as a GitHub App with a role line; merge gated by CLEAR+green
- deploy: systemd timer for the headless tick, optional webhook receiver to keep the queue fresh between runs; Nomad job for a local llama.cpp model (prose only)

## Quick start
Polling needs `gh` 2.72 or newer, because older versions cannot report which issues a PR closes.
```
cp config/config.example.toml ~/.config/pm-loop/config.toml   # bot app id/key, repos, models, llm endpoint
export PATH=$PWD/bin:$PATH
pm events poll && pm board            # seed the poller, see the board
pm premerge OWNER/REPO 123            # checklist
pm run --dry --force                  # the brief one headless tick would send
python3 -m unittest tests/test_pmloop.py tests/test_backlog.py
```
Enable the plugin: `/plugin marketplace add <this repo>` → `/plugin install pm-loop@mason-tools`. Two supported ways to trigger a tick, no bespoke poller needed: unattended via `deploy/systemd/*` (`systemctl --user enable --now pm-loop.timer`), or interactively by running `/pm-loop` yourself — by hand, or on a cadence with Claude Code's own `/loop` (e.g. `/loop 10m /pm-loop`). `pm events serve` (the webhook receiver) only keeps the queue fresh between runs; it never triggers a tick on its own.

## Backlog
`pm board` lists the open issues that have no open PR and no `needs-owner` label. An issue has an open PR when GitHub links them, when the PR body says `for #N`, or when the PR branch is `dev/<issue>-<slug>`. `pm next [--max N]` reads GitHub live and prints which of them may start now, which are held, and how many wait for a free lane. Neither command starts anything. The `[backlog]` settings control the order, the cap, and whether a tick starts issues.

| setting | default | effect |
|---|---|---|
| `first_label` | `"ready"` | Issues with this label come first. After that, the oldest issue comes first. An empty value puts no issue first. |
| `max_lanes` | `2` | `pm next` offers no more issues once this many dev lanes run across all repos. New work and fixes both count. Reviewers do not. `pm lane` does not check the cap. |
| `auto_start` | `false` | When it is `false`, the backlog is information only, and an empty queue ends the tick. When it is `true`, a tick also runs on an empty queue if an issue may start, and the PM starts the issues that `pm next` lists under `start`. |

An issue is held when a dev lane for it is running, or when its dev lane ended and no PR is open. Start the second kind again by hand with `pm lane dev <repo> <issue>`.

An issue is also held when it overlaps other work in the same repo. The check compares the files and directories named in the issue text with the files changed by open PRs and with the paths named by issues that have a running lane or start first. A bare file name matches that file in any directory, and a directory matches everything below it.

The check cannot see a file that the issue does not name. If an issue names no file while other work is open, its row says that overlap is unknown. The check keeps at most 50 paths per issue, and an issue that reaches this limit gets the same warning. A dotted name such as `config.load` looks like a file name, so an issue that contains one does not get that warning. `pm board` lists the lanes that an interactive tick starts with the Agent tool, but it does not know their issues. They do not count toward the cap, and an issue whose agent failed is offered again.

## Lane worktrees
Each `pm brief dev`, `pm brief fix`, `pm lane dev` and `pm lane fix` creates a new git worktree for one lane, so two lanes never share a checkout. The worktrees are in `<state_dir>/worktrees`. They come from a clone that pm-loop keeps in `<state_dir>/repos`, so your own checkout is never touched. The clone uses your `gh` login.

- A fix lane pushes to the branch of the PR. It is refused for a PR from a fork, or if that branch is the base branch.
- An interactive lane owns the first worktree that it enters, and the lane guard refuses that worktree to every other lane.
- The guard refuses edits outside the lane's worktree and scratch directory, and it refuses git commands there that change something. It reads the command text, so it stops mistakes, not a script or an absolute path in a shell write. Set `lanes.deny_outside_worktree = false` to turn this rule off.
- When the lane ends, its worktree is removed with its ignored files. It is kept, and the reason is reported, if it holds uncommitted changes, unpushed commits or an unfinished rebase or merge, or if git reports an error. A commit that the lane reset away counts as unpushed. A commit that an amend or a rebase replaced on a branch does not count, even if the lane restored it later and then reset it away. Such a commit stays in the reflog of the clone until git expires it.
- A kept worktree, one from a brief that no lane used, and one from a lane that was killed stay until you remove them. Save the work, then run `git worktree remove <path>` in the clone.

## Checks per area
A repo can list the checks for each area in its own `.pm-loop.toml`. The briefs then name these checks, and a dev lane cannot push before it has run them. A repo without the table gets neither.

```toml
[gates]
"web/**" = ["npm test", "npm run typecheck"]
".github/**" = ["bash .github/scripts/selftest.sh"]
```

Each key is a path glob in quotes, and its value is a list of commands. The globs follow the same rule as `review.adversarial_paths`.

- A dev lane and its guard read the table from the lane's worktree. The reviewer brief reads it from the default branch, so a PR cannot drop its own checks. The dev brief lists every area, and the reviewer brief lists only the checks that fit the files of the PR.
- The guard refuses `git push` and the `push_branch` tool until every check that fits the outgoing files has passed in that worktree. Outgoing files are the files in commits of `HEAD` that are on no remote, and every uncommitted or untracked file. `lanes.deny_outside_worktree` does not change this rule.
- A run counts if the command is exactly the listed one, starts at the top of the worktree and exits with 0. It may follow `timeout N`, write its output to a file, and be part of a plain `&&` chain. A command with a pipe, `;`, `||` or `&` does not count, because these can hide a failure. A check that itself contains an operator counts only when it runs alone.
- A check counts once per worktree. A later edit does not reset it, so the brief tells the lane to run its checks again after the last change.
- Lanes have no background jobs, so a check must fit the timeout of a foreground Bash call. Leave a longer one to CI.
- The guard reads the command text, so it does not see a push inside a script.

## Time limits
`roles.<role>.max_wall_minutes` limits each lane. In spite of its name, it is compared with active time, so time in which the machine sleeps does not count. `0` turns the limit off. The PM has no limit. A value that is not a number also leaves the role without a limit, and `pm board` prints the error.

| role | default |
|---|---|
| `dev` | `45` |
| `review_light` | `10` |
| `review_adversarial` | `30` |
| `spike` | `60` |

- The clock starts when `pm lane` launches the lane, or at the first tool call of a lane that the Agent tool started. A lane that is resumed after it ended gets a new clock. After a reboot, only the time since the boot counts.
- The guard never stops a lane. Over the limit it refuses edits and every shell command that does not read or ship. These still run:
  - `git` with `add`, `commit`, `push`, `status`, `diff`, `log`, `show`, `switch`, `branch`, `rev-parse`, `fetch` or `ls-files`, without options that run a program or write to a file
  - `git rm --cached` and `git restore --staged`, which take a file out of the next commit and leave it on disk
  - the `pm git-env` line from the brief
  - `cd`, `head`, `tail`, `cat`, `wc`, `grep`, `echo`, `printf`, `pwd`, `ls` and `true`, without output to a file
  - `docker rm`, `docker stop`, `docker network rm` and `docker volume rm`
  - for a dev lane, the checks under `[gates]` in a form that counts as a run, and edits in its scratch directory, for a PR body
- Reading tools and the GitHub tools are not limited, so the lane can still open its PR, comment or post its verdict.
- `pm board` lists the running lanes with their active time, wall time, limit and last call. It leaves out a lane without a call for 24 hours, because a killed lane never reports its end.
- When a lane ends, its active and wall time go to the PM. A `pm lane` puts them in its `lane_done` event and in `pm lane list`. A lane that the Agent tool ran in the background ends without this report.
