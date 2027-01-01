#!/usr/bin/env python3
import re, sys, os
from pathlib import Path
from _common import read, deny, in_subagent, cfg, lane_key, pm_role
from _checks import counted
from _confine import Confinement, Refused, checkout_of, first_directory, pushed_from
from _shipping import only_ships
from pmloop import brief, clock, gates, worktree

END = ""
PRINTS_ITS_ARGUMENTS = (("grep",), ("echo",), ("git", "commit"), ("gh", "pr", "create"))
ONLY_READS_ITS_INPUT = (("grep",), ("head",), ("tail",), ("wc",))
SAFE_BESIDE_TEXT = PRINTS_ITS_ARGUMENTS + ONLY_READS_ITS_INPUT + (("cd",), ("git", "add"), ("git", "push", END))
SHELL_TOKEN = re.compile(
    r"""(?P<blank>[ \t]+)
    |(?P<discard>(?:2>&1|[12&]?>[ ]?/dev/null)(?![^\s;|&]))
    |(?P<separator>&&|\|\||[;|&\n])
    |(?P<word>(?:[A-Za-z0-9_./:=,@%+*?~-]|'[^']*'|"(?:[^"\\$`]|\\.)*")+)""",
    re.S | re.X,
)

def starts_with(words, commands):
    return any(tuple([*words, END][:len(c)]) == c for c in commands)

def without_inert_text(cmd):
    commands, allowed, words, start, pos = [], SAFE_BESIDE_TEXT, [], 0, 0
    while pos < len(cmd):
        token = SHELL_TOKEN.match(cmd, pos)
        if not token:
            return cmd
        if token.lastgroup == "word":
            words.append(token.group())
        elif token.lastgroup == "separator" and words:
            commands.append((words, allowed, cmd[start:pos]))
            words, start = [], pos
            allowed = ONLY_READS_ITS_INPUT if token.group() == "|" else SAFE_BESIDE_TEXT
        pos = token.end()
    if words:
        commands.append((words, allowed, cmd[start:]))
    if not all(starts_with(words, allowed) for words, allowed, _ in commands):
        return cmd
    return "".join(source for words, _, source in commands if not starts_with(words, PRINTS_ITS_ARGUMENTS))

def own_worktree(h, settings):
    if given := os.environ.get(worktree.ENV):
        return Path(given).resolve()
    return worktree.held_by(settings, h["agent_id"]) if h.get("agent_id") else None

def lane_worktree(h, settings, target):
    if own := own_worktree(h, settings):
        return own
    wanted = h.get("agent_id") and target and worktree.containing(settings, target)
    return wanted if wanted and worktree.claim(wanted, h["agent_id"]) else None

def edited_file(h, inp):
    return Path(h.get("cwd") or "/", inp.get("file_path") or inp.get("notebook_path") or "").resolve()

def confine(h, settings, tool, inp):
    cwd = Path(h["cwd"]).resolve() if h.get("cwd") else None
    target = (first_directory(inp.get("command", "")) or cwd) if tool == "Bash" else edited_file(h, inp)
    tree = lane_worktree(h, settings, target)
    if not tree:
        raise Refused("you have no worktree yet, or another lane owns the one you named. Start with `cd <worktree from your brief> &&`. If your brief names none, or it is gone, stop and report that")
    lane = Confinement(tree, worktree.scratch(tree))
    advice = f"Work only in {tree} and put throwaway files in {lane.scratch}"
    if not lane.owns(target):
        raise Refused(f"start the command with `cd {tree} &&`. {advice}" if tool == "Bash" else f"{target} is outside your worktree. {advice}")
    if tool == "Bash":
        try:
            lane.check(inp.get("command", ""), target)
        except Refused as e:
            raise Refused(f"{e}. {advice}")

def require_checks(h, settings, tool, inp):
    cwd = Path(h.get("cwd") or "/").resolve()
    if tool == "Bash":
        cmd = inp.get("command", "")
        pushed = pushed_from(cmd, first_directory(cmd) or cwd)
    else:
        pushed = [Path(cwd, inp.get("worktree") or own_worktree(h, settings) or "").resolve()]
    for tree in filter(None, map(checkout_of, pushed)):
        if missing := gates.missing(tree):
            raise Refused(f"{tree} has changes whose checks have not passed there: {', '.join(f'`{c}`' for c in missing)}. {gates.how_to_run(tree)}")

def checks_run_by(h, cmd):
    try:
        return counted(cmd, h.get("cwd"))[1]
    except ValueError:
        return []

def keep_to_limit(h, settings, role, tool, inp):
    limit = clock.limit(settings, role)
    spent = clock.spent(settings, lane_key(h)) if limit.minutes else None
    if not clock.over(spent, limit):
        return
    scratch = role == "dev" and (tree := own_worktree(h, settings)) and worktree.scratch(tree)
    if tool == "Bash":
        cmd = inp.get("command", "")
        allowed = only_ships(cmd, checks_run_by(h, cmd) if role == "dev" else [])
    else:
        allowed = scratch and edited_file(h, inp).is_relative_to(scratch)
    if not allowed:
        ships = "`git` to commit, unstage, push and read, the checks of this repo" if role == "dev" else "`git` to read"
        body = f" A PR body may still go in {scratch} with the Write tool." if scratch else ""
        raise Refused(f"this lane is over its time limit ({clock.describe(spent, limit)}). Only these commands still run: {ships}, plain reading commands such as `cat` and `grep`, and the removal of your own containers, "
                      f"all without output to a file.{body} Now {brief.AFTER_LIMIT[role]}")

h = read(); settings = cfg(h); c = settings["lanes"]; tool = h.get("tool_name"); inp = h.get("tool_input") or {}
if (in_subagent(h) or os.environ.get("PM_LOOP_AGENT_TYPE")) and (pm_role(h) or c.get("guard_all_subagents")):
    if tool == "Agent" and c.get("deny_subagents", True):
        deny("lane rule: lanes never spawn sub-agents (a fork redoes the task and opens duplicate PRs). Report the need in your final message.")
    if tool == "Bash":
        if inp.get("run_in_background") and c.get("deny_background", True):
            deny("lane rule: no background jobs; run it in the foreground with a bounded `timeout`.")
        cmd = inp.get("command", "")
        if re.search(r"(while|until)\b.*\bgh (pr checks|run (view|list))", cmd, re.S) or re.search(r"\bgh (pr checks|run watch)\b.*--watch", cmd) and not re.search(r"\btimeout\s+\d", cmd):
            deny("lane rule: never poll CI from a turn; use `pm watch pr <owner/repo> <n> --timeout N` once, or finish your turn.")
        runnable = without_inert_text(cmd)
        if c.get("deny_bulk_docker", True):
            if re.search(r"\bdocker\s+ps\s+-(aq|qa)\b", runnable):
                deny("lane rule: never run `docker ps -aq` (a bulk listing that feeds wiping containers you did not create). Name every container you create with the issue number and remove only those, by name.")
            if re.search(r"\bdocker\s+system\s+prune\b", runnable):
                deny("lane rule: never run `docker system prune`; it removes resources you did not create. Remove only your own named containers/networks/volumes.")
            if re.search(r"\bdocker\s+rm\s+-f\b[^;&|\n]*\$\(", runnable):
                deny("lane rule: never run `docker rm -f` with a `$(...)` command substitution; that's a bulk removal of every matching container. Remove only the specific containers you created, by name.")
        if c.get("deny_sudo_systemctl", True) and re.search(r"\bsudo\b.*\bsystemctl\b", runnable, re.S):
            deny("lane rule: never start/stop/restart system services with `sudo systemctl` on the host. If a daemon isn't running, report it and stop.")
    if tool != "Agent" and (role := pm_role(h)):
        pushes_by_mcp = tool.endswith("__push_branch")
        try:
            if not pushes_by_mcp:
                keep_to_limit(h, settings, role, tool, inp)
            if role == "dev" and c.get("deny_outside_worktree", True) and not pushes_by_mcp:
                confine(h, settings, tool, inp)
            if role == "dev" and (tool == "Bash" or pushes_by_mcp):
                require_checks(h, settings, tool, inp)
        except Exception as e:
            deny(f"lane rule: {e}.")
sys.exit(0)
