#!/usr/bin/env python3
import re, sys
from pathlib import Path
from _common import read, pm_role
from _confine import _is_operator, _tokens, _without_heredoc_text, first_directory
from pmloop import gates

NOT_A_PASS = ("backgroundTaskId", "interrupted", "returnCodeInterpretation")
CHANGES_DIRECTORY = {"cd", "pushd", "popd"}
REDIRECTIONS = {">", ">>", "<", "&>", "&>>", ">&"}
TIMEOUT = r"(?:timeout[ \t]+(?:(?:(?:-[ks][ \t]*|--(?:kill-after|signal)[= \t][ \t]*)[\w.]+|-[fv]|--foreground|--verbose)[ \t]+)*\d+(?:\.\d+)?[smhd]?[ \t]+)?"
TARGET = r"""(?:[\w./:=,@%+~${}-]|"[^"`(]*"|'[^']*')+"""
OUTPUT = rf"(?:(?:[ \t]+[12]|[ \t]*&?)>>?[ \t]*{TARGET}|(?:[ \t]+[12]|[ \t]*)>&[12])*"

def without_directory(cmd):
    directory = first_directory(cmd)
    head, _, rest = cmd.partition("&&")
    return (directory, rest) if directory and len(_tokens(head)) == 2 else (directory, cmd)

def is_plain(part):
    words = _tokens(part)
    return (not CHANGES_DIRECTORY & set(words) and part.count("(") == part.count(")") and part.count("`") % 2 == 0
            and not any(w.startswith("#") or _is_operator(w) and w not in REDIRECTIONS for w in words))

def chain(cmd):
    parts = [p.strip() for p in _without_heredoc_text(cmd).replace("\\\n", " ").split("&&")]
    try:
        return parts if all(map(is_plain, parts)) else []
    except ValueError:
        return []

def passed(cmd, checks):
    ran = [cmd.strip(), *chain(cmd)]
    return [c for c in checks if any(re.fullmatch(TIMEOUT + re.escape(c) + OUTPUT, r) for r in ran)]

h = read(); inp = h.get("tool_input") or {}; response = h.get("tool_response") or {}
if pm_role(h) == "dev" and h.get("tool_name") == "Bash" and not inp.get("run_in_background") and not any(response.get(k) for k in NOT_A_PASS):
    try:
        directory, cmd = without_directory(inp.get("command", ""))
        top = directory or Path(h.get("cwd") or "/").resolve()
        listed = gates.of_checkout(top) if (top / ".git").exists() else {}
        if ran := passed(cmd, {c for checks in listed.values() for c in checks}):
            gates.record(top, ran)
    except ValueError:
        pass
sys.exit(0)
