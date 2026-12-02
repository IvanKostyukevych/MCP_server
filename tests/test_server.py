"""Protocol-level tests: talk to the server through a real MCP client."""

import json
import os
import sys
from pathlib import Path

import httpx
import pytest
from mcp import Client, MCPError, StdioServerParameters

from dev_assistant.config import Settings
from dev_assistant.github import GitHubClient
from dev_assistant.server import create_server

from .test_github import ok_handler


@pytest.fixture
def notes_dir(tmp_path: Path) -> Path:
    d = tmp_path / "notes"
    d.mkdir()
    (d / "asyncio.md").write_text(
        "# Python asyncio\n\nUse asyncio.gather for concurrency.\n", encoding="utf-8"
    )
    (tmp_path / "secret.md").write_text("TOP SECRET", encoding="utf-8")
    return d


@pytest.fixture
def server(notes_dir):
    settings = Settings(notes_dir=notes_dir, github_token=None, http_timeout=5)
    github = GitHubClient(transport=httpx.MockTransport(ok_handler))
    return create_server(settings, github=github)


def text_of(result) -> str:
    return "".join(getattr(c, "text", "") for c in result.content)


async def test_lists_capabilities(server):
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == {"search_notes", "add_note", "get_github_repo_info"}
        # Every tool and every argument is documented for the model.
        for tool in tools.values():
            assert tool.description and len(tool.description) > 40
            for prop in tool.input_schema["properties"].values():
                assert prop.get("description"), f"{tool.name} has an undocumented argument"
        assert tools["search_notes"].annotations.read_only_hint is True

        resources = (await c.list_resources()).resources
        assert [str(r.uri) for r in resources] == ["notes://list"]
        prompts = (await c.list_prompts()).prompts
        assert [p.name for p in prompts] == ["summarize_notes"]


# ---- search_notes -----------------------------------------------------------------


async def test_search_notes_tool(server):
    async with Client(server) as c:
        r = await c.call_tool("search_notes", {"query": "gather"})
        assert not r.is_error
        assert r.structured_content["count"] == 1
        assert r.structured_content["results"][0]["name"] == "asyncio.md"


async def test_search_notes_rejects_empty_query(server):
    async with Client(server) as c:
        r = await c.call_tool("search_notes", {"query": ""})
        assert r.is_error


# ---- add_note ---------------------------------------------------------------------


async def test_add_note_tool(server, notes_dir):
    async with Client(server) as c:
        r = await c.call_tool("add_note", {"title": "Docker tips", "content": "Use slim images."})
        assert not r.is_error
        assert r.structured_content["name"] == "docker-tips.md"
        assert (notes_dir / "docker-tips.md").is_file()

        dup = await c.call_tool("add_note", {"title": "Docker tips", "content": "again"})
        assert dup.is_error
        assert "already exists" in text_of(dup)


async def test_add_note_traversal_is_contained(server, notes_dir, tmp_path):
    async with Client(server) as c:
        r = await c.call_tool("add_note", {"title": "../../pwned", "content": "x"})
        assert not r.is_error
        assert (notes_dir / "pwned.md").is_file()
        assert not (tmp_path / "pwned.md").exists()


# ---- get_github_repo_info ---------------------------------------------------------


async def test_github_tool(server):
    async with Client(server) as c:
        r = await c.call_tool("get_github_repo_info", {"owner": "octo", "repo": "hello"})
        assert not r.is_error
        assert r.structured_content["stars"] == 42
        assert r.structured_content["last_commit"]["message"] == "Fix bug"


async def test_github_tool_error_is_reported_to_model(server):
    async with Client(server) as c:
        r = await c.call_tool("get_github_repo_info", {"owner": "octo", "repo": "../x"})
        assert r.is_error
        assert "Invalid GitHub repository name" in text_of(r)


# ---- resources & prompt -----------------------------------------------------------


async def test_notes_list_resource(server):
    async with Client(server) as c:
        r = await c.read_resource("notes://list")
        data = json.loads(r.contents[0].text)
        assert [n["name"] for n in data] == ["asyncio.md"]


async def test_note_resource_and_traversal(server):
    async with Client(server) as c:
        r = await c.read_resource("notes://asyncio.md")
        assert "asyncio.gather" in r.contents[0].text
        # Refused twice over: the SDK's resource_security rejects '..' in template
        # params, and NotesStore._safe_path would refuse it anyway.
        for uri in ("notes://..%2Fsecret.md", "notes://../secret.md", "notes://..%5Csecret.md"):
            with pytest.raises(MCPError):
                await c.read_resource(uri)
        with pytest.raises(MCPError, match="not found"):
            await c.read_resource("notes://missing.md")


async def test_summarize_prompt(server):
    async with Client(server) as c:
        r = await c.get_prompt("summarize_notes", {"topic": "asyncio"})
        text = r.messages[0].content.text
        assert "Summarize my notes about asyncio" in text
        assert "search_notes" in text


# ---- end-to-end over real stdio ---------------------------------------------------


async def test_stdio_end_to_end(notes_dir):
    """Start the server as a subprocess like Claude Code does.

    Also proves nothing but JSON-RPC is written to stdout (logs would break it).
    """
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "dev_assistant.server"],
        env={**os.environ, "NOTES_DIR": str(notes_dir)},
    )
    async with Client(params) as c:
        r = await c.call_tool("search_notes", {"query": "asyncio"})
        assert not r.is_error
        assert r.structured_content["count"] == 1
