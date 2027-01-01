from __future__ import annotations
import re
from pathlib import Path
from _confine import _is_operator, _tokens, _without_heredoc_text, first_directory
from pmloop import gates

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

def counted(cmd, cwd):
    directory, cmd = without_directory(cmd)
    top = directory or Path(cwd or "/").resolve()
    listed = gates.of_checkout(top) if (top / ".git").exists() else {}
    return top, passed(cmd, {c for checks in listed.values() for c in checks})
