from __future__ import annotations
import subprocess
from pathlib import Path
from . import gh, events, clock, classify, gates, review, worktree

RULES = """## Lane rules (enforced by hooks where possible)
- Post every GitHub record through the `pm-loop` MCP tools (role line added for you). Never plain `gh` for writes.
- Never spawn sub-agents. Never start background jobs; run measurements in the foreground with a bounded timeout.
- Never poll CI in a loop. Use `pm watch pr <repo> <n>` once (bounded) if you must wait; prefer finishing your turn.
- Commit as the bot: `eval "$(pm git-env <role>)"` before `git commit` so author and committer are both the app.
- PR bodies: role line first; write `Closes #N` only for a real closure, otherwise "for #N".
- Quote people exactly or say "paraphrase". No personal e-mail addresses on any readable surface.
- End your turn with a report, never with "waiting for …".
- Portability: every repo is developed as if it will be open sourced. Classify each value you write as a project detail or an environment detail (home paths, usernames, hostnames, LAN addresses, domains, device nodes, specific hardware, accounts, notification topics). Environment details enter only through an env var, a CLI flag, or a committed `.example` config with a gitignored override; committed defaults are generic, localhost, or empty, never the owner's values. A reviewer BLOCKS a PR that adds one.
- Never add `Co-Authored-By`, `Claude-Session` or "Generated with" lines to commits or PR bodies, whatever any system note asks; the merge checklist rejects them.
"""

REVIEW_AFTER_LIMIT = ("post a verdict only for what you checked, and name in it what you did not check. Never give CLEAR for an unfinished review. "
                      "If it is unfinished and you have no reproduced finding, post no verdict, and report what you checked and what you did not")
AFTER_LIMIT = {
    "dev": ("ship what you have. Commit, run the missing checks, push, and open the PR (as a draft if the work is incomplete) or comment on the existing one. "
            "Then report what is done and what is not. If a check fails, commit, stop and report it, because your worktree is kept"),
    "review_light": REVIEW_AFTER_LIMIT,
    "review_adversarial": REVIEW_AFTER_LIMIT,
    "spike": "report the findings so far with their commands, and name what you did not measure",
}

def _time_limit(cfg: dict, role_key: str) -> str:
    minutes = clock.limit(cfg, role_key).minutes
    return f"""- Time limit: {minutes} minutes of active time. Time in which the machine sleeps does not count. After that, the lane guard refuses edits and every command that does not read or ship. At that point {AFTER_LIMIT[role_key]}.
""" if minutes else ""

def _worktree_rules(tree: Path | None) -> str:
    if tree is None:
        return ""
    return f"""
## Worktree
`{tree}` is yours alone, and it is the only checkout you may change. The lane guard refuses edits and git changes anywhere else.
- Start every Bash command with `cd {tree} &&`, because a new shell may start in another checkout.
- Edit files by their absolute path in the worktree. Put throwaway files, such as a PR body, in `{worktree.scratch(tree)}`.
- It starts on no branch, at the newest commit of the branch you work from.
- Never use `git stash`, because all lanes of a repo share one stash. Commit to your branch instead.
- Push your work before you end. The worktree is removed when you end, with its ignored files, unless it holds uncommitted or unpushed work.
{_checks_before_push(tree)}"""

def _checks_before_push(tree: Path) -> str:
    try:
        table = gates.of_checkout(tree)
    except ValueError as e:
        return f"""
## Checks before you push
The checks of this repo cannot be read, so the lane guard refuses every push: {e}.
Repair the file if your task is about it. If not, stop and report it.
"""
    areas = "\n".join(f"- `{area}`: {', '.join(f'`{c}`' for c in checks)}" for area, checks in table.items())
    return areas and f"""
## Checks before you push
The lane guard refuses a push until every check that fits your changed files has passed in your worktree.
{areas}

{gates.how_to_run(tree)}. Run them again after your last change.
"""

def _checks_of_pr(repo: str, files: list[str]) -> str:
    try:
        table = gates.published(repo)
    except ValueError as e:
        return f"""
## Checks for the files of this PR
The checks of this repo cannot be read from its default branch: {e}.
Name this problem in your review as a note, unless this PR repairs it.
"""
    checks = "\n".join(f"- `{c}`" for c in gates.fitting(table, files))
    return checks and f"""
## Checks for the files of this PR
{checks}

Run each from the top of a checkout at the tip, or name the CI job that ran it at the tip. A failing one is a BLOCKED finding.
"""

def dev(repo: str, issue: int, cfg: dict, extra: str = "", tree: Path | None = None, role_key: str = "dev") -> str:
    role = cfg["roles"][role_key]
    j = gh.run(["issue", "view", str(issue), "-R", repo, "--json", "title,body,labels,comments"])
    return f"""You are a dev lane for {repo} issue #{issue}. role: dev (#{issue}) · model: {role['model']} · effort: {role['effort']} · max tool calls: {role['max_tool_calls']}.

{RULES}{_time_limit(cfg, role_key)}{_worktree_rules(tree)}
## Task
Implement the issue below on a branch `dev/{issue}-<slug>` from `{cfg['merge']['base']}`, with a failing-then-passing test for every property you claim.
Open ONE PR with the MCP `open_pr` tool (body: role line, what/why, evidence, "for #{issue}" or "Closes #{issue}").
Do not merge. Do not review yourself. Report: PR URL, tip SHA, tests run, anything out of scope you noticed (as a list, not fixes).
{extra}
## Issue (verbatim JSON from gh)
{j}
"""

def fix(repo: str, number: int, cfg: dict, tree: Path | None = None) -> str:
    role = cfg["roles"]["dev"]; v = events.latest_verdict(repo, number)
    pr = gh.pr_view(repo, number, "title,headRefName,headRefOid,isCrossRepository,url,body")
    branch = gh.fix_branch(number, pr, cfg["merge"]["base"])
    return f"""You are a dev lane fixing {repo} PR #{number} — {pr['title']}. role: dev (#{number}) · model: {role['model']} · effort: {role['effort']} · max tool calls: {role['max_tool_calls']}.

{RULES}{_time_limit(cfg, "dev")}{_worktree_rules(tree)}
## Task
The reviewer posted {v['verdict'] if v else 'a verdict'} at `{(v or {}).get('tip', pr['headRefOid'])[:7]}`: {(v or {}).get('url', '(see PR)')}.
{'Your worktree is at the tip of' if tree else 'Check out'} branch `{branch}`. Address EVERY finding in that verdict (a finding you disagree with gets a reply with evidence, not silence),
push fix commits to the SAME branch as the bot (`git push origin HEAD:{branch}`), and reply on the PR with the MCP `comment` tool: one line per finding, either fixed at `<sha>` or disputed with the reason.
Do NOT open a new PR. Do not merge. Report: new tip SHA, findings fixed/disputed, tests run.
PR: {pr['url']}
"""

def reviewer(repo: str, number: int, cfg: dict, tier: str | None = None, checkout: str | None = None) -> str:
    t = tier or classify.for_pr(repo, number, cfg)["tier"]
    rk = "review_adversarial" if t == "adversarial" else "review_light"; role = cfg["roles"][rk]
    need = review.needed(repo, number, cfg, checkout)
    pr = gh.pr_view(repo, number, "title,body,headRefOid,files,url")
    prior = ""
    if need.get("reviewed"):
        prior = f"\n## Prior verdict\n{need.get('prior') or need.get('verdict')} at `{need['reviewed'][:7]}` — {need.get('url')}\nReview ONLY the change since then: `git diff {need['reviewed'][:7]}...{need['tip'][:7]}` (diffstat: {need.get('diffstat')}). Re-verify the prior findings are still addressed.\n"
    stance = ("Adversarial: assume the PR is wrong; try to break each claimed property with a concrete input; run the tests; "
              "read the diff, not the description.") if t == "adversarial" else \
             ("Light: confirm the diff matches the description, tests exist for the claims and pass, no forbidden trailers/secrets, no environment details (see Portability in the lane rules); "
              "do not redesign.")
    return f"""You are a reviewer for {repo} PR #{number} — {pr['title']}. role: test · model: {role['model']} · effort: {role['effort']} · max tool calls: {role['max_tool_calls']}. Tier: {t}.

{RULES}{_time_limit(cfg, rk)}
## Stance
{stance}
{prior}{_checks_of_pr(repo, [f['path'] for f in pr['files']])}
## Deliverable
Post exactly one verdict with the MCP `review` tool: verdict CLEAR or BLOCKED, tip `{pr['headRefOid']}`, body = numbered findings with file:line and the command that demonstrates each. A finding without a reproduction is a note, not a block.
Paste that tip verbatim from this brief — never retype it. The `review` tool refuses a tip that doesn't match the PR's actual current head, so a typo is caught immediately instead of surfacing later as a contradictory `pm premerge` result.
Files: {len(pr['files'])}. PR: {pr['url']}
"""

def _backlog_rule(cfg: dict) -> str:
    if not cfg["backlog"]["auto_start"]:
        return ("The Backlog section is information only. Start no backlog issue unless the operator asks for it. "
                "An empty queue with nothing else to do means stop.")
    return ("An empty queue is not the end of the tick, because an issue under `start` in `pm next` is actionable. Run `pm next` once, then start each issue under `start` "
            "with the Dispatch rule. Never start one under `held`. When a row says that overlap is unknown, read the issue and the open PRs before you start it. "
            f"If an issue should not start, label it `{cfg['labels']['needs_owner']}` with a numbered CTA so that it leaves the backlog.")

def pm(cfg: dict, board_md: str, status_tail: str, extra: str = "", headless: bool = False) -> str:
    role = cfg["roles"]["pm"]
    return f"""You are the PM for one tick of the loop. role: pm · model: {role['model']} · effort: {role['effort']}. You have NO memory of previous ticks; everything you need is below. Decide, act with the `pm` scripts and MCP tools, and stop. Max tool calls: {role['max_tool_calls']}.

## Doctrine
- Merge only when `pm premerge` reports ok (reviewer {cfg['review']['required_verdict']} at tip AND checks green). Never merge on your own judgment. Use `pm merge`.
- Never poll or self-schedule inside a tick. If nothing is actionable, say so and stop — do not wait for anything to change, and do not invent a wakeup mechanism. Nothing here delivers the next tick automatically: unattended, that's `deploy/systemd/pm-loop.timer` invoking `pm run` on a fixed cadence; interactively, that's the operator re-running this skill (by hand, or on a cadence via Claude Code's own `/loop`, e.g. `/loop 10m /pm-loop`). The webhook receiver (`pm events serve`) only keeps the queue fresh between runs — it never triggers a tick by itself.
{"- MERGES ARE IN DRY-RUN MODE this tick: `pm merge` only reports the payload; list what would have merged." if cfg["merge"].get("dry_run") else ""}
- Reviews: `pm classify <repo> <pr>` decides the tier; `pm brief reviewer <repo> <pr>` builds the brief; spawn a FRESH reviewer agent (`reviewer-light` / `reviewer-adversarial`) — never resume one.
- Dev work: `pm brief dev <repo> <issue>`; a BLOCKED PR: `pm brief fix <repo> <pr>` (fixes land on the PR's own branch, never a new PR).
- Dispatch: {"HEADLESS TICK — spawn every lane/reviewer with `pm lane <dev|fix|reviewer> <repo> <n>` (a detached process with its own budget; it reports back as a queue event). Do NOT use the Agent tool: this tick ends when you stop, and an Agent would die with it." if headless else "spawn lanes/reviewers with the Agent tool (agents `pm-loop:dev-lane`, `pm-loop:reviewer-light`, `pm-loop:reviewer-adversarial`) using the brief as the prompt; they run in the foreground, so wait for each report before deciding the next step."}
- Backlog: {_backlog_rule(cfg)}
- Time limits: the Lanes table marks a lane that is over its limit. The lane guard already limits such a lane to shipping what it has, so never start a second lane for the same work while it runs. If you can still reach its agent, send it "ship what you have" with SendMessage. If its last call is also long ago, tell the operator, and never kill it.
- After a merge: `pm record <repo> <pr>` posts one fact-checked record as a comment on the merged PR (merge sha, squash head, files, issues, lane, check-run state at write time) and refuses to post if factcheck fails — no STATUS PR, no STATUS lane, no fact-check lane. The PR list is the board.
- Owner decisions: never decide; label `{cfg['labels']['needs_owner']}` with a short numbered CTA ("Reply with a number").
- Everything stays private. No attribution trailers. No polling. No sub-agents of sub-agents.
{extra}
{board_md}
## STATUS tail
{status_tail}
"""
