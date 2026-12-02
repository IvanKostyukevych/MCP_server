"""Markdown notes storage, sandboxed to a single folder.

Security model
--------------
Every path this module touches is built from user (i.e. model) input. An LLM can be
prompt-injected (e.g. by text inside a note or a web page) into asking for
``../../.ssh/id_rsa`` or ``C:/Windows/...``. So we never trust a name directly:

1. Titles are turned into a safe *slug* (letters, digits, ``-``, ``_`` only).
2. Every final path goes through :meth:`NotesStore._safe_path`, which resolves it
   (following ``..`` and symlinks) and checks it is still inside the notes root.

Both layers exist on purpose (defence in depth): the slug stops traversal in
``add_note``, and ``_safe_path`` stops it everywhere else, including symlinks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

MAX_TITLE_LEN = 100
MAX_CONTENT_LEN = 100_000
MAX_QUERY_LEN = 200
MAX_SNIPPETS_PER_NOTE = 3
NOTE_SUFFIX = ".md"

# Device names Windows refuses to use as file names.
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


class NotesError(Exception):
    """Base class for expected, user-facing notes errors."""


class InvalidInputError(NotesError):
    pass


class NoteExistsError(NotesError):
    pass


class NoteNotFoundError(NotesError):
    pass


class PathTraversalError(NotesError):
    pass


@dataclass(frozen=True)
class NoteInfo:
    name: str  # file name, e.g. "python-asyncio.md"
    title: str
    size_bytes: int
    modified: str  # ISO 8601, UTC


@dataclass(frozen=True)
class SearchHit:
    name: str
    title: str
    score: int
    snippets: list[str]


def slugify(title: str) -> str:
    """Turn a free-form title into a safe file stem.

    ``\\w`` is Unicode-aware, so non-Latin titles (e.g. Cyrillic) are kept.
    Everything else (``/``, ``\\``, ``.``, ``:``, spaces...) becomes ``-``.
    """
    slug = re.sub(r"[^\w-]+", "-", title.strip().lower()).strip("-_")
    slug = re.sub(r"-{2,}", "-", slug)[:MAX_TITLE_LEN]
    if not slug:
        raise InvalidInputError("Title must contain at least one letter or digit.")
    if slug in _WINDOWS_RESERVED:
        slug = f"{slug}-note"
    return slug


def _extract_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip() or fallback
    return fallback


class NotesStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- security -----------------------------------------------------------------

    def _safe_path(self, name: str) -> Path:
        """Resolve ``name`` relative to the root and refuse anything outside it."""
        if not name or "\x00" in name:
            raise InvalidInputError("Invalid note name.")
        candidate = (self.root / name).resolve()  # collapses '..' and follows symlinks
        if not candidate.is_relative_to(self.root) or candidate == self.root:
            raise PathTraversalError(f"Access denied: '{name}' is outside the notes folder.")
        return candidate

    # ---- queries ------------------------------------------------------------------

    def _iter_note_paths(self) -> list[Path]:
        paths = []
        for p in sorted(self.root.glob(f"*{NOTE_SUFFIX}")):
            try:
                safe = self._safe_path(p.name)  # drops symlinks pointing outside the root
            except PathTraversalError:
                continue
            if safe.is_file():
                paths.append(p)
        return paths

    def _read(self, path: Path) -> str:
        # Explicit UTF-8: the Windows default (e.g. cp1251) would garble notes.
        return path.read_text(encoding="utf-8", errors="replace")

    def list_notes(self) -> list[NoteInfo]:
        notes = []
        for p in self._iter_note_paths():
            stat = p.stat()
            notes.append(
                NoteInfo(
                    name=p.name,
                    title=_extract_title(self._read(p), fallback=p.stem),
                    size_bytes=stat.st_size,
                    modified=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                )
            )
        return notes

    def read_note(self, name: str) -> str:
        if not name.endswith(NOTE_SUFFIX):
            name += NOTE_SUFFIX
        path = self._safe_path(name)
        if not path.is_file():
            raise NoteNotFoundError(f"Note '{name}' not found.")
        return self._read(path)

    def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """Case-insensitive full-text search; a note matches if it contains ALL terms.

        Score = total number of term occurrences (title matches count double).
        """
        query = (query or "").strip()
        if not query:
            raise InvalidInputError("Query must not be empty.")
        if len(query) > MAX_QUERY_LEN:
            raise InvalidInputError(f"Query is too long (max {MAX_QUERY_LEN} characters).")
        if not 1 <= limit <= 50:
            raise InvalidInputError("limit must be between 1 and 50.")

        terms = [t.casefold() for t in query.split()]
        hits: list[SearchHit] = []
        for path in self._iter_note_paths():
            text = self._read(path)
            haystack = text.casefold()
            if not all(t in haystack for t in terms):
                continue
            title = _extract_title(text, fallback=path.stem)
            score = sum(haystack.count(t) for t in terms)
            score += sum(title.casefold().count(t) for t in terms)
            snippets = [
                line.strip()
                for line in text.splitlines()
                if line.strip() and any(t in line.casefold() for t in terms)
            ][:MAX_SNIPPETS_PER_NOTE]
            hits.append(SearchHit(name=path.name, title=title, score=score, snippets=snippets))

        hits.sort(key=lambda h: (-h.score, h.name))
        return hits[:limit]

    # ---- commands -----------------------------------------------------------------

    def add_note(self, title: str, content: str) -> NoteInfo:
        title = (title or "").strip()
        if not title:
            raise InvalidInputError("Title must not be empty.")
        if len(title) > MAX_TITLE_LEN:
            raise InvalidInputError(f"Title is too long (max {MAX_TITLE_LEN} characters).")
        if content is None or not content.strip():
            raise InvalidInputError("Content must not be empty.")
        if len(content) > MAX_CONTENT_LEN:
            raise InvalidInputError(f"Content is too long (max {MAX_CONTENT_LEN} characters).")

        path = self._safe_path(slugify(title) + NOTE_SUFFIX)
        body = f"# {title}\n\n{content.strip()}\n"
        try:
            # Mode "x" = create exclusively: atomic "fail if exists", no silent overwrite.
            with path.open("x", encoding="utf-8", newline="\n") as f:
                f.write(body)
        except FileExistsError:
            raise NoteExistsError(
                f"A note named '{path.name}' already exists. Choose a different title."
            ) from None

        stat = path.stat()
        return NoteInfo(
            name=path.name,
            title=title,
            size_bytes=stat.st_size,
            modified=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        )
