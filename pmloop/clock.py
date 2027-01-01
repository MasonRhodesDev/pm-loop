from __future__ import annotations
import contextlib, json, math, os, re, time
from pathlib import Path
from typing import NamedTuple

ENV = "PM_LOOP_LANE_ID"
KEY = re.compile(r"[A-Za-z0-9][\w.-]{0,199}")
SILENT_MINUTES = 24 * 60
FORGOTTEN_MINUTES = 30 * SILENT_MINUTES

def _minutes_since(moment: float) -> float:
    return max(0.0, time.time() - moment) / 60

class Elapsed(NamedTuple):
    active: float
    wall: float

class Limit(NamedTuple):
    minutes: int
    fault: str = ""

class Clock(NamedTuple):
    role: str
    name: str
    wall: float
    monotonic: float
    last_call: float

    def elapsed(self) -> Elapsed:
        wall, now = max(0.0, time.time() - self.wall), time.monotonic()
        rebooted = now < self.monotonic
        return Elapsed(min(now if rebooted else now - self.monotonic, wall) / 60, wall / 60)

    def silent_minutes(self) -> float:
        return _minutes_since(self.last_call)

def _file(cfg: dict, key: str | None) -> Path | None:
    return Path(cfg["state_dir"], "clocks", f"{key}.json") if KEY.fullmatch(key or "") else None

def _ended(file: Path) -> Path:
    return file.with_suffix(".ended")

def _read(file: Path) -> Clock | None:
    try:
        r = json.loads(file.read_text())
        return Clock(str(r["role"]), str(r["name"]), float(r["wall"]), float(r["monotonic"]), file.stat().st_mtime)
    except (OSError, ValueError, KeyError, TypeError):
        return None

def _forget_old(directory: Path) -> None:
    for file in directory.iterdir():
        with contextlib.suppress(FileNotFoundError):
            if _minutes_since(file.stat().st_mtime) > FORGOTTEN_MINUTES:
                file.unlink()

def touch(cfg: dict, key: str | None, role: str, name: str) -> None:
    if not (file := _file(cfg, key)):
        return
    if _read(file):
        os.utime(file)
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    _forget_old(file.parent)
    file.unlink(missing_ok=True)
    with contextlib.suppress(FileExistsError), open(file, "x") as fh:
        json.dump({"role": role, "name": name, "wall": time.time(), "monotonic": time.monotonic()}, fh)

def spent(cfg: dict, key: str | None) -> Elapsed | None:
    found = (file := _file(cfg, key)) and _read(file)
    return found.elapsed() if found else None

def stop(cfg: dict, key: str | None) -> None:
    if (file := _file(cfg, key)) and file.exists():
        file.replace(_ended(file))

def take(cfg: dict, key: str | None) -> Elapsed | None:
    if not (file := _file(cfg, key)):
        return None
    found = _read(file) or _read(_ended(file))
    for f in (file, _ended(file)):
        f.unlink(missing_ok=True)
    return found.elapsed() if found else None

def limit(cfg: dict, role: str) -> Limit:
    value = cfg["roles"].get(role, {}).get("max_wall_minutes") or 0
    try:
        if value is True:
            raise TypeError
        return Limit(max(0, math.ceil(float(value))))
    except (TypeError, ValueError, OverflowError):
        return Limit(0, f"roles.{role}.max_wall_minutes must be a number of minutes, not {value!r:.60}. Until it is repaired, this role has no time limit")

def faults(cfg: dict) -> list[str]:
    return [found.fault for role in cfg["roles"] if (found := limit(cfg, role)).fault]

def over(elapsed: Elapsed | None, limit: Limit) -> bool:
    return bool(elapsed and limit.minutes) and elapsed.active > limit.minutes

def describe(elapsed: Elapsed, limit: Limit) -> str:
    allowed = f"{limit.minutes} min" if limit.minutes else f"none ({limit.fault})" if limit.fault else "none"
    return f"active {elapsed.active:.0f} min, wall {elapsed.wall:.0f} min, limit {allowed}"

def running(cfg: dict) -> list[Clock]:
    clocks = filter(None, map(_read, Path(cfg["state_dir"], "clocks").glob("*.json")))
    return sorted((c for c in clocks if c.silent_minutes() < SILENT_MINUTES), key=lambda c: c.wall)
