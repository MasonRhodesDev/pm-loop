from __future__ import annotations
import fcntl, os, re, secrets, shutil, subprocess
from pathlib import Path
from . import config, gh

ENV = "PM_LOOP_LANE_WORKTREE"
GITHUB_LOGIN = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")
UNFINISHED = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
REWRITE = re.compile(r"commit \(amend\)|(rebase|pull)\b.*\(finish\)")

class GitError(RuntimeError):
    pass

def _git(cwd: Path, *args: str, stdin: str | None = None) -> str:
    p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, errors="replace", input=stdin, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if p.returncode:
        raise GitError(f"git {args[0]} failed: {p.stderr.strip()[-500:]}")
    return p.stdout.strip()

def root(cfg: dict) -> Path:
    return config.state_dir(cfg).resolve() / "worktrees"

def scratch(tree: Path) -> Path:
    return tree.with_name(tree.name + ".scratch")

def _owner_file(tree: Path) -> Path:
    return tree.with_name(tree.name + ".owner")

def _updated_clone(cfg: dict, repo: str) -> Path:
    clone = config.state_dir(cfg).resolve() / "repos" / repo
    clone.parent.mkdir(parents=True, exist_ok=True)
    with open(clone.with_name(clone.name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if clone.exists():
            _git(clone, *GITHUB_LOGIN, "fetch", "--quiet", "origin")
        else:
            partial = clone.with_name(clone.name + ".partial")
            shutil.rmtree(partial, ignore_errors=True)
            _git(clone.parent, *GITHUB_LOGIN, "clone", "--quiet", "--no-checkout", f"https://github.com/{repo}.git", str(partial))
            partial.rename(clone)
    return clone

def create(cfg: dict, kind: str, repo: str, number: int) -> Path:
    branch = gh.fix_branch(number, gh.pr_view(repo, number, "headRefName,isCrossRepository"), cfg["merge"]["base"]) if kind == "fix" else cfg["merge"]["base"]
    clone = _updated_clone(cfg, repo)
    tree = root(cfg) / f"{repo.split('/')[-1]}-{kind}-{number}-{secrets.token_hex(4)}"
    scratch(tree).mkdir(parents=True)
    _git(clone, "worktree", "add", "--quiet", "--detach", str(tree), f"origin/{branch}")
    return tree

def claim(tree: Path, owner: str) -> bool:
    try:
        with open(_owner_file(tree), "x") as fh:
            fh.write(owner)
        return True
    except FileExistsError:
        return _owner_file(tree).read_text() == owner

def held_by(cfg: dict, owner: str) -> Path | None:
    return next((f.with_suffix("") for f in root(cfg).glob("*.owner") if f.read_text() == owner and f.with_suffix("").is_dir()), None)

def containing(cfg: dict, path: Path) -> Path | None:
    top = root(cfg)
    if not path.is_relative_to(top) or path == top:
        return None
    tree = top / path.relative_to(top).parts[0]
    return tree if (tree / ".git").exists() else None

def _replaced(tree: Path, unpushed: list[str]) -> set[str]:
    replaced, newer = set(), {}
    for entry in _git(tree, "log", "-g", "-z", "--branches", "--format=%H%x09%gD%x09%gs").split("\0"):
        old, _, rest = entry.partition("\t")
        selector, _, how = rest.partition("\t")
        branch = selector.split("@{")[0]
        new, how_replaced = newer.get(branch, ("", ""))
        if old in unpushed and REWRITE.match(how_replaced):
            replaced.update(_git(tree, "rev-list", old, "--not", new, "--remotes").split())
        newer[branch] = old, how
    return replaced

def _lost_with(tree: Path) -> str | None:
    if _git(tree, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        return "it holds uncommitted changes"
    git_dir = Path(_git(tree, "rev-parse", "--absolute-git-dir"))
    if any((git_dir / name).exists() for name in UNFINISHED):
        return "a rebase, merge, cherry-pick or revert is unfinished"
    visited = {_git(tree, "rev-parse", "HEAD"), *_git(tree, "log", "-g", "--format=%H", "HEAD").split()}
    unpushed = _git(tree, "rev-list", "--stdin", "--not", "--remotes", stdin="\n".join(visited)).split()
    on_branches = set(_git(tree, "rev-list", "--branches", "--not", "--remotes").split())
    replaced = _replaced(tree, unpushed) - on_branches
    if missing := [c for c in unpushed if c not in replaced]:
        return f"it holds {len(missing)} unpushed commit(s): {', '.join(c[:12] for c in missing[:10])}"
    return None

def finish(tree: Path) -> str | None:
    try:
        if reason := _lost_with(tree):
            return f"worktree {tree} was kept because {reason}"
        _git(Path(_git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")), "worktree", "remove", str(tree))
    except (GitError, OSError) as e:
        return f"worktree {tree} was kept because {e}"
    shutil.rmtree(scratch(tree), ignore_errors=True)
    _owner_file(tree).unlink(missing_ok=True)
    return None
