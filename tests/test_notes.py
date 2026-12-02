import os
from pathlib import Path

import pytest

from dev_assistant.notes import (
    InvalidInputError,
    NoteExistsError,
    NoteNotFoundError,
    NotesStore,
    PathTraversalError,
    slugify,
)


@pytest.fixture
def store(tmp_path: Path) -> NotesStore:
    root = tmp_path / "notes"
    root.mkdir()
    (root / "asyncio.md").write_text(
        "# Python asyncio\n\nUse asyncio.gather for concurrency.\nAvoid time.sleep.\n",
        encoding="utf-8",
    )
    (root / "docker.md").write_text(
        "# Docker\n\nMulti-stage builds keep images small.\n", encoding="utf-8"
    )
    (root / "ignored.txt").write_text("asyncio but not markdown", encoding="utf-8")
    return NotesStore(root)


# ---- slugify ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Hello World", "hello-world"),
        ("../../etc/passwd", "etc-passwd"),
        ("C:\\Windows\\System32", "c-windows-system32"),
        ("Заметка про MCP", "заметка-про-mcp"),
        ("CON", "con-note"),
    ],
)
def test_slugify(title, expected):
    assert slugify(title) == expected


def test_slugify_rejects_symbol_only_title():
    with pytest.raises(InvalidInputError):
        slugify("../..//")


# ---- search_notes -----------------------------------------------------------------


def test_search_finds_case_insensitive(store):
    hits = store.search("ASYNCIO")
    assert [h.name for h in hits] == ["asyncio.md"]
    assert hits[0].title == "Python asyncio"
    assert any("gather" in s for s in hits[0].snippets)


def test_search_requires_all_terms(store):
    assert store.search("asyncio docker") == []
    assert [h.name for h in store.search("multi-stage images")] == ["docker.md"]


def test_search_ignores_non_markdown(store):
    assert all(h.name.endswith(".md") for h in store.search("asyncio"))


def test_search_no_results(store):
    assert store.search("kubernetes") == []


@pytest.mark.parametrize("query", ["", "   ", "x" * 201])
def test_search_validates_query(store, query):
    with pytest.raises(InvalidInputError):
        store.search(query)


def test_search_validates_limit(store):
    with pytest.raises(InvalidInputError):
        store.search("asyncio", limit=0)


# ---- add_note ---------------------------------------------------------------------


def test_add_note_creates_file(store):
    info = store.add_note("Git Tips", "Use `git switch -c` to create a branch.")
    assert info.name == "git-tips.md"
    text = (store.root / "git-tips.md").read_text(encoding="utf-8")
    assert text.startswith("# Git Tips\n")
    assert [h.name for h in store.search("git switch")] == ["git-tips.md"]


def test_add_note_unicode(store):
    info = store.add_note("Заметка", "Привет, мир")
    assert store.read_note(info.name).endswith("Привет, мир\n")


def test_add_note_does_not_overwrite_existing(store):
    # "Docker" slugifies to the existing docker.md
    with pytest.raises(NoteExistsError):
        store.add_note("Docker", "overwrite attempt")
    assert "Multi-stage" in (store.root / "docker.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("title", "content"),
    [("", "body"), ("   ", "body"), ("Title", ""), ("Title", "  \n "), ("x" * 101, "body")],
)
def test_add_note_validates_input(store, title, content):
    with pytest.raises(InvalidInputError):
        store.add_note(title, content)


def test_add_note_traversal_title_stays_inside(store, tmp_path):
    info = store.add_note("../../evil", "payload")
    assert (store.root / info.name).is_file()
    assert not (tmp_path / "evil.md").exists()


# ---- path traversal ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["../secret.md", "..\\secret.md", "sub/../../secret.md", "/etc/passwd", "C:/Windows/win.ini", ".."],
)
def test_read_note_blocks_traversal(store, name):
    with pytest.raises((PathTraversalError, NoteNotFoundError)):
        store.read_note(name)


def test_read_note_cannot_read_file_outside_root(store, tmp_path):
    (tmp_path / "secret.md").write_text("TOP SECRET", encoding="utf-8")
    with pytest.raises(PathTraversalError):
        store.read_note("../secret.md")


def test_symlink_outside_root_is_ignored(store, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("# Secret\nasyncio TOP SECRET", encoding="utf-8")
    try:
        os.symlink(secret, store.root / "link.md")
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks needs extra privileges on this OS")
    assert "link.md" not in [n.name for n in store.list_notes()]
    assert all("SECRET" not in s for h in store.search("asyncio") for s in h.snippets)
    with pytest.raises(PathTraversalError):
        store.read_note("link.md")


# ---- list -------------------------------------------------------------------------


def test_list_notes(store):
    notes = store.list_notes()
    assert [(n.name, n.title) for n in notes] == [
        ("asyncio.md", "Python asyncio"),
        ("docker.md", "Docker"),
    ]
