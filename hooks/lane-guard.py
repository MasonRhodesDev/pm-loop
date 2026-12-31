#!/usr/bin/env python3
import re, sys, os
from _common import read, deny, in_subagent, cfg, pm_role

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

h = read(); c = cfg(h)["lanes"]; tool = h.get("tool_name"); inp = h.get("tool_input") or {}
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
sys.exit(0)
