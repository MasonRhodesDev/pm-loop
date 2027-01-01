from __future__ import annotations
import re
from itertools import takewhile
from _checks import OUTPUT, TIMEOUT

BLANK = re.compile(r"(?:[ \t]|\\\n)+|#[^\n]*")
HARMLESS_REDIRECTION = re.compile(r"(?:(?:[12]?|&)>>?[ \t]*/dev/null|[12]?>&[12])(?![^\s;|&)])|<<<|<(?![<&(>])")
HEREDOC = re.compile(r"<<-?[ \t]*(?:(?P<quote>['\"])(?P<quoted>[^'\"\n]+)(?P=quote)|(?P<bare>\w+))")
QUOTE, OPENS_SUBSTITUTION, CLOSES_SUBSTITUTION = re.compile('"'), re.compile(r"\$\("), re.compile(r"\)")
SEPARATOR = re.compile(r"&&|\|\||[;|\n]")
TEXT = re.compile(r"""(?:[^\s'"\\$`;&|()<>]|\\.|'[^']*'|\$(?![('"]))+""", re.S)
QUOTED_TEXT = re.compile(r"""(?:[^"\\$`]|\\.|\$(?!\())+""", re.S)
SHIPS = re.compile(rf"""{TIMEOUT}(?:
    (?:(?:cd|head|tail|cat|wc|grep|echo|printf|pwd|ls|true
        |docker\ (?:rm|stop|(?:network|volume)\ rm))(?:\ .*)?)
    |pm\ git-env\ [\w-]+
    |eval\ "\$\(pm\ git-env\ [\w-]+\)")""", re.S | re.X)

GIT = re.compile(rf"{TIMEOUT}git ")
QUOTING = re.compile(r"""['"\\]""")
GLOBAL_FLAGS = {"--no-pager", "-P", "--no-optional-locks"}
HARMLESS_SETTING = re.compile(r"(?:(?:user|author|committer|color|advice)\.[\w.-]+|commit\.gpgsign|core\.quotepath)=", re.I)
SHIPPING_VERBS = {"add", "commit", "push", "status", "switch", "branch", "rev-parse", "fetch", "ls-files", "diff", "log", "show"}
RUNS_OR_WRITES = {"fetch": re.compile(r"--upl"), "push": re.compile(r"--exec|--e(?:xe?)?(?:=|$)|--rece"), **dict.fromkeys(("diff", "log", "show"), re.compile(r"--ou"))}
UNSTAGES = {
    "rm": ({"--cached"}, re.compile(r"--cached|--force|--quiet|--dry-run|--ignore-unmatch|-[rfqn]+")),
    "restore": ({"--staged", "-S"}, re.compile(r"--staged|--quiet|--source=.+|-[Sq]+|-s.+", re.S)),
}

class Unreadable(ValueError):
    pass

class Script:
    def __init__(self, text: str, checks: list[str]):
        self.text, self.at, self.commands = text, 0, []
        self.check = re.compile(rf"{TIMEOUT}(?:{'|'.join(map(re.escape, checks)) or '(?!)'}){OUTPUT}(?=\s*(?:&&|\Z))")
        self.read_commands()
        if self.at < len(text):
            raise Unreadable

    def take(self, pattern: re.Pattern) -> re.Match | None:
        if found := pattern.match(self.text, self.at):
            self.at = found.end()
        return found

    def read_commands(self, nested: bool = False) -> None:
        words, heredocs = [], []
        while self.at < len(self.text) and not (nested and self.text[self.at] == ")"):
            if self.take(BLANK) or self.take(HARMLESS_REDIRECTION) or not nested and not words and self.take(self.check):
                continue
            if heredoc := self.take(HEREDOC):
                heredocs.append(heredoc)
            elif separator := self.take(SEPARATOR):
                self.commands.append(words)
                words = []
                while separator.group() == "\n" and heredocs:
                    self.skip_body(heredocs.pop(0))
            else:
                words.append(self.read_word())
        self.commands.append(words)

    def skip_body(self, heredoc: re.Match) -> None:
        body = self.take(re.compile(rf"(.*?)^\t*{re.escape(heredoc['quoted'] or heredoc['bare'])}$", re.S | re.M))
        if not body or heredoc["bare"] and re.search(r"(?<!\\)(?:`|\$\()", body[1]):
            raise Unreadable

    def read_word(self) -> str:
        start = self.at
        while self.take(TEXT) or self.read_substitution() or self.read_quoted():
            pass
        if self.at == start:
            raise Unreadable
        return self.text[start:self.at]

    def read_quoted(self) -> bool:
        if not self.take(QUOTE):
            return False
        while not self.take(QUOTE):
            if not self.take(QUOTED_TEXT) and not self.read_substitution():
                raise Unreadable
        return True

    def read_substitution(self) -> bool:
        if not self.take(OPENS_SUBSTITUTION):
            return False
        self.read_commands(nested=True)
        if not self.take(CLOSES_SUBSTITUTION):
            raise Unreadable
        return True

def git_ships(words: list[str]) -> bool:
    words = [QUOTING.sub("", w) for w in words]
    while words and words[0].startswith("-"):
        option, *words = words
        if option in ("-C", "-c"):
            value, *words = words or [""]
            if option == "-c" and not HARMLESS_SETTING.match(value):
                return False
        elif option not in GLOBAL_FLAGS:
            return False
    verb, *rest = words or [""]
    if verb in UNSTAGES:
        required, harmless = UNSTAGES[verb]
        before_paths = list(takewhile(lambda w: w != "--", rest))
        return bool(required & set(before_paths)) and all(harmless.fullmatch(w) if w.startswith("-") else not re.search(r"[${]", w) for w in before_paths)
    return verb in SHIPPING_VERBS and not (verb in RUNS_OR_WRITES and any(map(RUNS_OR_WRITES[verb].search, rest)))

def ships(words: list[str]) -> bool:
    text = " ".join(words)
    if git := GIT.match(text):
        return git_ships(words[len(git.group().split()):])
    return bool(SHIPS.fullmatch(text))

def only_ships(cmd: str, checks: list[str]) -> bool:
    try:
        return all(ships(words) for words in Script(cmd, checks).commands if words)
    except Unreadable:
        return False
