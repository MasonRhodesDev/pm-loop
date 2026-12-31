from __future__ import annotations
import re
from urllib.parse import unquote

BLOB_RE = re.compile(r"https?://github\.com/[^/\s]+/[^/\s]+/blob/[^/\s]+/([^\s<>()`\"|*#?]+)")
URL_RE = re.compile(r"\w+://[^\s<>()`\"|*]+")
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
    blobs = [unquote(p).rstrip(".,;:!]'") for p in BLOB_RE.findall(text)]
    text = URL_RE.sub(" ", text).replace("/>", ">")
    named = [t for t in _tokens(text) if _names_file_or_directory(t)]
    coded = [t for span in CODE_RE.findall(text) for t in _tokens(span) if "/" in t]
    cleaned = {LEADING_RE.sub("", t).rstrip("/") for t in blobs + named + coded}
    return sorted(cleaned - {""})

def overlap(a: str, b: str) -> bool:
    return f"/{a}/" in f"/{b}/" or f"/{b}/" in f"/{a}/"
