from __future__ import annotations
import json, tomllib
from pathlib import Path
from . import classify, gh, worktree

FILE = ".pm-loop.toml"
RECORD = "pm-loop-checks.jsonl"
OUTGOING = (
    ("log", "-z", "--format=", "--name-only", "--no-renames", "-c", "HEAD", "--not", "--remotes"),
    ("diff", "-z", "--name-only", "--no-renames", "HEAD"),
    ("ls-files", "-z", "--others", "--exclude-standard"),
)

def parse(text: str) -> dict[str, list[str]]:
    try:
        table = tomllib.loads(text).get("gates", {})
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{FILE} is not valid TOML: {e}") from e
    if not isinstance(table, dict):
        raise ValueError(f"`gates` in {FILE} must be a table")
    for area, checks in table.items():
        if not isinstance(checks, list) or not checks or not all(isinstance(c, str) and c.strip() for c in checks):
            raise ValueError(f'"{area}" under [gates] in {FILE} must be a non-empty list of commands')
    return {area: [c.strip() for c in checks] for area, checks in table.items()}

def of_checkout(tree: Path) -> dict[str, list[str]]:
    try:
        return parse((tree / FILE).read_text())
    except FileNotFoundError:
        return {}

def published(repo: str) -> dict[str, list[str]]:
    try:
        return parse(gh.run(["api", f"repos/{repo}/contents/{FILE}", "-H", "Accept: application/vnd.github.raw+json"]))
    except gh.GhError as e:
        if "HTTP 404" not in str(e):
            raise
        return {}

def fitting(table: dict[str, list[str]], files: list[str]) -> list[str]:
    return list(dict.fromkeys(c for area, checks in table.items() if any(classify._match(f, [area]) for f in files) for c in checks))

def outgoing(tree: Path) -> list[str]:
    return [f for listing in OUTGOING for f in worktree._git(tree, *listing).split("\0") if f]

def _record_file(tree: Path) -> Path:
    return Path(worktree._git(tree, "rev-parse", "--absolute-git-dir")) / RECORD

def record(tree: Path, checks: list[str]) -> None:
    with open(_record_file(tree), "a") as fh:
        fh.writelines(json.dumps({"passed": c}) + "\n" for c in checks)

def missing(tree: Path) -> list[str]:
    table = of_checkout(tree)
    if not table:
        return []
    file = _record_file(tree)
    passed = {json.loads(line)["passed"] for line in file.read_text().splitlines()} if file.exists() else set()
    return [c for c in fitting(table, outgoing(tree)) if c not in passed]

def how_to_run(tree: Path) -> str:
    return (f"Run each as `cd {tree} && <check>`, exactly as written, in an earlier call than the push. Use no pipe, `;` or `||`, because only a visible exit code counts. "
            "A plain `&&` chain is fine, and so is output redirected to a file outside the worktree. Run a check that itself contains an operator alone. "
            "Give a slow check a longer Bash timeout, because a check that moves to the background does not count. If a check cannot pass here, stop and report it, and do not work around it")
