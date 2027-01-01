#!/usr/bin/env python3
import re, sys, os
from pathlib import Path
from _common import read, deny, in_subagent, cfg, pm_role
from _confine import Confinement, Refused, checkout_of, first_directory, pushed_from
from pmloop import gates, worktree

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

def lane_worktree(h, settings, target):
    if given := os.environ.get(worktree.ENV):
        return Path(given).resolve()
    owner = h.get("agent_id")
    if not owner:
        return None
    if held := worktree.held_by(settings, owner):
        return held
    wanted = target and worktree.containing(settings, target)
    return wanted if wanted and worktree.claim(wanted, owner) else None

def confine(h, settings, tool, inp):
    cwd = Path(h["cwd"]).resolve() if h.get("cwd") else None
    if tool == "Bash":
        target = first_directory(inp.get("command", "")) or cwd
    else:
        target = Path(cwd or "/", inp.get("file_path") or inp.get("notebook_path") or "").resolve()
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
        own = os.environ.get(worktree.ENV) or h.get("agent_id") and worktree.held_by(settings, h["agent_id"])
        pushed = [Path(cwd, inp.get("worktree") or own or "").resolve()]
    for tree in filter(None, map(checkout_of, pushed)):
        if missing := gates.missing(tree):
            raise Refused(f"{tree} has changes whose checks have not passed there: {', '.join(f'`{c}`' for c in missing)}. {gates.how_to_run(tree)}")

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
    if tool != "Agent" and pm_role(h) == "dev":
        pushes_by_mcp = tool.endswith("__push_branch")
        try:
            if c.get("deny_outside_worktree", True) and not pushes_by_mcp:
                confine(h, settings, tool, inp)
            if tool == "Bash" or pushes_by_mcp:
                require_checks(h, settings, tool, inp)
        except Exception as e:
            deny(f"lane rule: {e}.")
sys.exit(0)
