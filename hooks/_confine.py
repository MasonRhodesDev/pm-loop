from __future__ import annotations
import re, shlex
from pathlib import Path

OPERATORS = set(";&|()<>\n`")
READS = {"blame", "cat-file", "describe", "diff", "fetch", "grep", "log", "ls-files", "ls-remote", "ls-tree", "merge-base", "rev-list", "rev-parse", "show", "status", "version"}
PRINTS = (("grep",), ("echo",), ("printf",), ("git", "commit"), ("gh", "pr", "create"))
BEFORE_A_COMMAND = {"if", "then", "else", "elif", "while", "until", "do", "{", "!", "time", "builtin", "command"}
OTHER_REPOSITORY = ("GIT_DIR=", "GIT_WORK_TREE=", "GIT_COMMON_DIR=")
OTHER_REPOSITORY_OPTIONS = ("--git-dir", "--work-tree", "core.worktree")
HEREDOC = re.compile(r"(?P<line>[^\n]*)<<-?[ \t]*(?P<quote>['\"]?)(?P<end>\w+)(?P=quote)(?P<rest>[^\n]*)\n(?P<body>.*?)\n?[ \t]*(?P=end)(?=\W|$)", re.S)
RUNS_ITS_INPUT = re.compile(r"(^|[\s|;&(/])(ba|z|da|k)?sh(\s|$)")
CHANGES_DIRECTORY_OR_GIT = re.compile(r"\b(cd|pushd|git|GIT_DIR|GIT_WORK_TREE)\b")

class Refused(Exception):
    pass

def _without_heredoc_text(cmd: str) -> str:
    return HEREDOC.sub(lambda m: m.group() if RUNS_ITS_INPUT.search(m["line"] + m["rest"]) else m["line"] + m["rest"] + "\n", cmd)

def _tokens(cmd: str) -> list[str]:
    lexer = shlex.shlex(_without_heredoc_text(cmd), posix=True, punctuation_chars="".join(OPERATORS))
    lexer.whitespace, lexer.commenters, lexer.whitespace_split = " \t\r", "", True
    return list(lexer)

def _is_operator(token: str) -> bool:
    return bool(token) and set(token) <= OPERATORS

def checkout_of(path: Path) -> Path | None:
    return next((p for p in (path, *path.parents) if (p / ".git").exists()), None)

def first_directory(cmd: str) -> Path | None:
    try:
        tokens = _tokens(cmd)
    except ValueError:
        return None
    if tokens[:1] != ["cd"] or len(tokens) < 2 or not tokens[1].startswith("/") or not Path(tokens[1]).is_dir():
        return None
    separator = [*tokens, "\n"][2]
    return Path(tokens[1]).resolve() if _is_operator(separator) and separator.strip("\n") in ("", "&&", ";") else None

class Confinement:
    def __init__(self, tree: Path, scratch: Path):
        self.tree, self.scratch = tree, scratch
        self.pushes: list[Path | None] = []

    def owns(self, path: Path | None) -> bool:
        return path is not None and (path.is_relative_to(self.tree) or path.is_relative_to(self.scratch))

    def check(self, cmd: str, here: Path | None) -> None:
        try:
            tokens = _tokens(cmd)
        except ValueError:
            if CHANGES_DIRECTORY_OR_GIT.search(cmd):
                raise Refused("the quoting of this command cannot be read, so split it or simplify it")
            return
        outer, words = [], []
        for token in [*tokens, ";"]:
            if not _is_operator(token):
                words.append(token)
            elif "(" in token or ")" in token or not set(token) & set("<>"):
                here = self._after(words, here)
                words = []
                for char in token:
                    if char == "(":
                        outer.append(here)
                    elif char == ")" and outer:
                        here = outer.pop()

    def _after(self, words: list[str], here: Path | None) -> Path | None:
        while words and words[0] in BEFORE_A_COMMAND:
            words = words[1:]
        prints = any(tuple(words[:len(p)]) == p for p in PRINTS)
        for word in words:
            if re.search(r"\s", word):
                self.check("\n".join(re.findall(r"(?:\$\(|`)(.*)", word, re.S)) if prints else word, here)
            elif word.startswith(OTHER_REPOSITORY):
                raise Refused("it points git at another repository")
        if prints:
            return here
        if words and words[0] in ("cd", "pushd", "popd"):
            return self._directory(next((w for w in words[1:] if w == "-" or not w.startswith("-")), "~"), here) if words[0] != "popd" else None
        for i, word in enumerate(words):
            if word == "git" or word.endswith("/git"):
                self._git(words[i + 1:], here)
            if words[i:i + 3] == ["gh", "pr", "checkout"] and not self.owns(here):
                raise Refused("`gh pr checkout` would run outside your worktree")
        return here

    def _resolve(self, target: str, here: Path | None) -> Path | None:
        if target == "-" or re.search(r"[$*?\[`]", target) or re.match(r"~[^/]", target):
            return None
        path = Path(target).expanduser()
        return (path if path.is_absolute() else here / path).resolve() if path.is_absolute() or here else None

    def _directory(self, target: str, here: Path | None) -> Path | None:
        path = self._resolve(target, here)
        if path and not self.owns(path) and checkout_of(path):
            raise Refused(f"{path} is in another checkout")
        return path

    def _git(self, words: list[str], here: Path | None) -> None:
        words = list(words)
        while words and words[0].startswith("-"):
            option = words.pop(0)
            value = words.pop(0) if option in ("-C", "-c") and words else ""
            if option == "-C":
                here = self._resolve(value, here)
            if option.startswith(OTHER_REPOSITORY_OPTIONS) or value.lower().startswith(OTHER_REPOSITORY_OPTIONS):
                raise Refused("it points git at another repository")
        if not words:
            return
        command, args = words[0], words[1:]
        if command == "push":
            self.pushes.append(here)
        if command == "worktree" and args[:1] != ["list"]:
            raise Refused("lanes never add, move or remove worktrees")
        if command == "stash" and args[:1] not in (["list"], ["show"]):
            raise Refused("all lanes of a repo share one stash, so commit to your branch instead")
        if any(a.startswith("--ignore-o") for a in args):
            raise Refused("another worktree may have that branch checked out")
        if command not in READS and not self.owns(here):
            raise Refused(f"`git {command}` would run outside your worktree")

class PushFinder(Confinement):
    def __init__(self):
        super().__init__(Path("/"), Path("/"))

    def _after(self, words: list[str], here: Path | None) -> Path | None:
        try:
            return super()._after(words, here)
        except Refused:
            return here

def pushed_from(cmd: str, start: Path) -> list[Path]:
    finder = PushFinder()
    try:
        finder.check(cmd, start)
    except Refused:
        return [first_directory(cmd.partition("&&")[0]) or start] if re.search(r"\bpush\b", cmd) else []
    return [here or start for here in finder.pushes]
