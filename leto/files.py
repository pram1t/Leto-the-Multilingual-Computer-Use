"""Finds files by what they are, not by typing filters into File Explorer. It only reads and copies: it never
changes, moves or deletes one, and never writes over one."""
from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .desktop import DesktopError

_KNOWN = {
    "downloads": "374DE290-123F-4565-9164-39C4925E467B", "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43", "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
}
_NOT_HERE = 0x1000 | 0x40000 | 0x400000
"""Offline or cloud-only: reading one would download it."""
_LEFTOVERS = {".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload"}
_PATIENCE = 45.0


@dataclass(frozen=True, slots=True)
class Found:
    path: Path
    size: int
    changed: float


@dataclass(slots=True)
class Result:
    folder: Path
    files: list[Found]
    """What was asked for. Of duplicates only the extra copies, never the one to keep."""
    groups: list[list[Found]] = field(default_factory=list)
    """Duplicates: files with the same contents, the one to keep first."""
    looked_at: int = 0
    skipped: int = 0
    complete: bool = True

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


def folder_of(name: str) -> Path:
    """A folder by its everyday name or its full path."""
    wanted = name.strip().strip('"')
    known = _KNOWN.get(wanted.lower().removesuffix(" folder").removeprefix("my ").strip())
    if known:
        guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(known).bytes_le)
        found = ctypes.c_wchar_p()
        # Asked of Windows, because OneDrive moves some of these.
        problem = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(found))
        try:
            if problem == 0 and found.value:
                return Path(found.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(found)
    path = Path(os.path.expandvars(wanted)).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise DesktopError(f"there is no folder {name!r}; give its full path, or one of {', '.join(_KNOWN)}")
    return path


def size_text(size: float) -> str:
    for unit in ("bytes", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _walk(folder: Path, inside: bool, result: Result, over) -> list[Found]:
    files: list[Found] = []
    waiting = [folder]
    while waiting:
        here = waiting.pop()
        try:
            with os.scandir(here) as entries:
                for entry in entries:
                    if over():
                        result.complete = False
                        return files
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        result.skipped += 1
                        continue
                    if entry.is_symlink() or entry.is_junction():
                        continue  # a link to elsewhere, perhaps back up here
                    if entry.is_dir(follow_symlinks=False):
                        if inside:
                            waiting.append(Path(entry.path))
                    elif info.st_file_attributes & _NOT_HERE:
                        result.skipped += 1
                    elif entry.name.lower() not in ("desktop.ini", "thumbs.db"):
                        files.append(Found(Path(entry.path), info.st_size, info.st_mtime))
        except OSError:
            result.skipped += 1
    result.looked_at = len(files)
    return files


def _print_of(path: Path, whole: bool, over) -> bytes | None:
    """Of the contents: of the first 64 KB, or of all of it. None if there is no time left."""
    digest = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as file:
        if not whole:
            digest.update(file.read(65536))
            return digest.digest()
        while block := file.read(1 << 20):
            if over():
                return None
            digest.update(block)
    return digest.digest()


def _same_contents(files: list[Found], result: Result, over) -> list[list[Found]]:
    groups: dict[object, list[Found]] = defaultdict(list)
    for f in files:
        if f.size:  # empty files are all "the same"
            groups[f.size].append(f)
    for whole in (False, True):
        finer: dict[object, list[Found]] = defaultdict(list)
        for key, group in groups.items():
            if len(group) < 2:
                continue
            if whole and group[0].size <= 65536:
                finer[key] = group  # all of it was compared already
                continue
            for f in group:
                if over():
                    result.complete = False
                    break
                try:
                    if (print_ := _print_of(f.path, whole, over)) is None:
                        result.complete = False
                        continue
                except OSError:
                    result.skipped += 1
                    continue
                finer[f.size, print_].append(f)
        groups = finer
    # Keep the one that was there first; among equals the plainest name, "report" before "report (1)".
    found = [sorted(g, key=lambda f: (round(f.changed), len(f.path.name), str(f.path))) for g in groups.values() if len(g) > 1]
    return sorted(found, key=lambda g: -g[0].size * (len(g) - 1))


def find(folder: str, kind: str, stop: threading.Event, days: int | None = None, megabytes: float | None = None,
         name: str | None = None, inside: bool = True) -> Result:
    ends = time.monotonic() + _PATIENCE

    def over() -> bool:
        return stop.is_set() or time.monotonic() > ends

    where = folder_of(folder)
    result = Result(where, [])
    files = _walk(where, inside, result, over)
    if name:
        files = [f for f in files if name.casefold() in f.path.name.casefold()]
    if days is not None or kind == "old":
        before = time.time() - (365 if days is None else max(days, 0)) * 86400
        files = [f for f in files if f.changed < before]
    if megabytes is not None or kind == "large":
        least = (100 if megabytes is None else max(megabytes, 0)) * 1048576
        files = [f for f in files if f.size >= least]
    if kind == "duplicates":
        result.groups = _same_contents(files, result, over)
        files = [f for group in result.groups for f in group[1:]]
    elif kind == "leftovers":
        files = [f for f in files if not f.size or f.path.suffix.lower() in _LEFTOVERS]
    elif kind == "old":
        files.sort(key=lambda f: f.changed)
    else:
        files.sort(key=lambda f: -f.size)
    result.files = files
    return result


def describe(result: Result, number: str, most: int = 30) -> str:
    def line(f: Found) -> str:
        return f"{f.path.relative_to(result.folder)} ({size_text(f.size)}, changed {datetime.fromtimestamp(f.changed):%d %b %Y})"

    lines = [f"{number}: {len(result.files)} files, {size_text(result.size)}, of {result.looked_at} looked at in {result.folder}"]
    if result.groups:
        lines[0] += f". These are extra copies in {len(result.groups)} groups with exactly the same contents; the first of each is kept out"
    if not result.complete:
        lines.append("NOT COMPLETE: there was no time for all of it. Say so when you give the number.")
    if result.skipped:
        lines.append(f"{result.skipped} could not be read or are only in the cloud, and are not counted.")
    if result.groups:
        lines += [f"- keep {line(g[0])}; same: {'; '.join(line(f) for f in g[1:6])}" for g in result.groups[:most]]
        left = len(result.groups) - most
    else:
        lines += [f"- {line(f)}" for f in result.files[:most]]
        left = len(result.files) - most
    if left > 0:
        lines.append(f"- and {left} more not shown here")
    return "\n".join(lines)


def copy(results: list[Result], to: str, stop: threading.Event) -> tuple[Path, int, int]:
    """Into a new folder on the desktop. Returns it, how many were copied and how many could not be."""
    name = "".join(c for c in to if c not in '<>:"/\\|?*' and ord(c) > 31).strip(" .")[:60] or "Leto copies"
    files = list({f.path: f for r in results for f in r.files}.values())
    if not files:
        raise DesktopError("that list is empty, there is nothing to copy")
    desk = folder_of("desktop")
    if shutil.disk_usage(desk).free < sum(f.size for f in files) + (1 << 30):
        raise DesktopError(f"not enough free space for {size_text(sum(f.size for f in files))}")
    target, n = desk / name, 1
    while True:
        try:
            target.mkdir()
            break
        except FileExistsError:
            n += 1
            target = desk / f"{name} {n}"
    done = failed = 0
    for f in files:
        if stop.is_set():
            break
        place, n = target / f.path.name, 1
        while place.exists():
            n += 1
            place = target / f"{f.path.stem} [{n}]{f.path.suffix}"
        try:
            shutil.copy2(f.path, place)
            done += 1
        except OSError:
            failed += 1
    return target, done, failed
