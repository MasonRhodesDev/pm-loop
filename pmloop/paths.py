from __future__ import annotations
import re
from urllib.parse import unquote

MAX_PATHS = 50
MAX_PATH_LENGTH = 200
BLOB_RE = re.compile(r"https?://github\.com/[^/\s]+/[^/\s]+/blob/[^/\s]+/([^\s<>()`\"|*#?]+)")
URL_RE = re.compile(r"\b\w+://[^\s<>()`\"|*]+")
CODE_RE = re.compile(r"`([^`\n]+)`")
TOKEN_RE = re.compile(r"[\w@+./-]+")
FILE_RE = re.compile(r"[^/.]\.[A-Za-z][A-Za-z0-9]*$")
ABBREVIATION_RE = re.compile(r"(?:[A-Za-z]\.)+[A-Za-z]|w/")
LEADING_RE = re.compile(r"^(?:\.*/)+")

def _tokens(text: str) -> list[str]:
    return [t.rstrip(".") for t in TOKEN_RE.findall(text)]

def _names_file_or_directory(token: str) -> bool:
    return not ABBREVIATION_RE.fullmatch(token) and (token.endswith("/") or bool(FILE_RE.search(token)))

def named_paths(text: str) -> list[str]:
    blobs = [p for raw in BLOB_RE.findall(text) if TOKEN_RE.fullmatch(p := unquote(raw).rstrip(".,;:!]'"))]
    text = URL_RE.sub(" ", text).replace("/>", ">")
    named = [t for t in _tokens(text) if _names_file_or_directory(t)]
    coded = [t for span in CODE_RE.findall(text) for t in _tokens(span) if "/" in t]
    cleaned = {LEADING_RE.sub("", t).rstrip("/") for t in blobs + named + coded}
    return sorted(p for p in cleaned if 0 < len(p) <= MAX_PATH_LENGTH)[:MAX_PATHS]

def overlap(a: str, b: str) -> bool:
    return f"/{a}/" in f"/{b}/" or f"/{b}/" in f"/{a}/"

def first_overlap(paths: list[str], others: list[str]) -> tuple[str, str] | None:
    path_text, other_text = ("\0".join(f"/{p}/" for p in group) for group in (paths, others))
    for path in paths:
        if f"/{path}/" in other_text:
            return path, next(o for o in others if overlap(path, o))
    for other in others:
        if f"/{other}/" in path_text:
            return next(p for p in paths if overlap(p, other)), other
    return None
