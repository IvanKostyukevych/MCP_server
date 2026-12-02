"""Personal dev assistant MCP server (MCP Python SDK v2, ``MCPServer`` = former FastMCP).

Run locally over stdio:  python -m dev_assistant.server

Why descriptions matter: the model never sees this code. All it gets is each tool's
name, description and JSON input schema (built from the type hints and
``Field(description=...)`` below). Those strings are the model's whole manual, so
they say *when* to use a tool, what each argument means, what it returns and its
limits. Vague descriptions lead to wrong tools, made-up arguments or no tool use at all.
"""

from __future__ import annotations

import logging
import sys
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from dev_assistant.config import Settings, load_settings
from dev_assistant.github import GitHubClient, GitHubError
from dev_assistant.notes import (
    MAX_CONTENT_LEN,
    MAX_QUERY_LEN,
    MAX_TITLE_LEN,
    NotesError,
    NotesStore,
)

# stdio transport: stdout carries JSON-RPC, so ALL logs must go to stderr.
logger = logging.getLogger("dev_assistant")


def create_server(
    settings: Settings | None = None, github: GitHubClient | None = None
) -> MCPServer:
    """Build the server. A factory (not a module global) keeps it testable."""
    settings = settings or load_settings()
    store = NotesStore(settings.notes_dir)
    github = github or GitHubClient(token=settings.github_token, timeout=settings.http_timeout)

    mcp = MCPServer(
        name="dev-assistant",
        version="0.1.0",
        instructions=(
            "Personal developer assistant. Use search_notes before answering questions "
            "about the user's own knowledge or past work; use add_note only when the user "
            "asks to save something; use get_github_repo_info for live public repo stats."
        ),
    )

    # ---- tools ------------------------------------------------------------------

    @mcp.tool(
        title="Search notes",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    def search_notes(
        query: Annotated[
            str,
            Field(
                description=(
                    "Words to look for. Case-insensitive; a note matches only if it "
                    "contains ALL the words. Example: 'docker compose'."
                ),
                min_length=1,
                max_length=MAX_QUERY_LEN,
            ),
        ],
        limit: Annotated[
            int, Field(description="Maximum number of notes to return.", ge=1, le=50)
        ] = 10,
    ) -> dict[str, Any]:
        """Full-text search over the user's personal Markdown notes.

        Use this when the user asks what they wrote, noted or know about a topic.
        Returns the best-matching notes (file name, title, score) with up to 3
        matching lines each. An empty list means nothing matched; try fewer or
        different words.
        """
        try:
            hits = store.search(query, limit=limit)
        except NotesError as e:
            raise ToolError(str(e)) from None
        logger.info("search_notes query=%r hits=%d", query, len(hits))
        return {
            "query": query,
            "count": len(hits),
            "results": [
                {"name": h.name, "title": h.title, "score": h.score, "snippets": h.snippets}
                for h in hits
            ],
        }

    @mcp.tool(
        title="Add note",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False,
            open_world_hint=False,
        ),
    )
    def add_note(
        title: Annotated[
            str,
            Field(
                description=(
                    "Short human-readable title. It also becomes the file name "
                    "(e.g. 'Git Tips' -> git-tips.md)."
                ),
                min_length=1,
                max_length=MAX_TITLE_LEN,
            ),
        ],
        content: Annotated[
            str,
            Field(
                description="Note body in Markdown. Do not repeat the title as a heading.",
                min_length=1,
                max_length=MAX_CONTENT_LEN,
            ),
        ],
    ) -> dict[str, Any]:
        """Create a new Markdown note in the user's notes folder.

        Use only when the user explicitly asks to save or remember something.
        It never overwrites: if a note with the same title exists, it returns an
        error, and you should ask the user for a different title.
        """
        try:
            info = store.add_note(title, content)
        except NotesError as e:
            raise ToolError(str(e)) from None
        logger.info("add_note created %s", info.name)
        return {"created": True, "name": info.name, "title": info.title, "uri": f"notes://{info.name}"}

    @mcp.tool(
        title="GitHub repository info",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
    )
    async def get_github_repo_info(
        owner: Annotated[
            str,
            Field(
                description="Repository owner (user or organization), e.g. 'modelcontextprotocol'.",
                min_length=1,
                max_length=39,
            ),
        ],
        repo: Annotated[
            str,
            Field(description="Repository name, e.g. 'python-sdk'.", min_length=1, max_length=100),
        ],
    ) -> dict[str, Any]:
        """Get live stats of a PUBLIC GitHub repository from the GitHub REST API.

        Returns description, stars, forks, open issues (GitHub counts open pull
        requests here too), default branch, primary language, archived flag, and the
        latest commit on the default branch (sha, first line of message, author, date).
        """
        try:
            info = await github.get_repo_info(owner, repo)
        except GitHubError as e:
            raise ToolError(str(e)) from None
        return info.to_dict()

    # ---- resources --------------------------------------------------------------

    @mcp.resource(
        "notes://list",
        name="notes-list",
        title="All notes",
        description="Index of all Markdown notes: file name, title, size and last modified time.",
        mime_type="application/json",
    )
    def list_notes() -> list[dict[str, Any]]:
        return [n.__dict__ for n in store.list_notes()]

    @mcp.resource(
        "notes://{name}",
        name="note",
        title="Single note",
        description="Full Markdown text of one note, by file name from notes://list.",
        mime_type="text/markdown",
    )
    def read_note(name: str) -> str:
        try:
            return store.read_note(name)
        except NotesError as e:
            raise ResourceError(str(e)) from None

    # ---- prompts ----------------------------------------------------------------

    @mcp.prompt(
        name="summarize_notes",
        title="Summarize my notes about a topic",
        description="Find the user's notes on a topic and write a structured summary.",
    )
    def summarize_notes(
        topic: Annotated[str, Field(description="Topic to summarize, e.g. 'asyncio'.")],
    ) -> str:
        return (
            f"Summarize my notes about {topic}.\n\n"
            f"1. Call the `search_notes` tool with a short query about \"{topic}\" "
            "(try synonyms or fewer words if nothing is found).\n"
            "2. For the most relevant results, read the full note via the "
            "`notes://{name}` resource.\n"
            "3. Write a concise summary: key points as bullets, then open questions "
            "or contradictions between notes.\n"
            "4. Cite the note file name after each point, e.g. (python-asyncio.md).\n"
            "Use only what is in my notes; if they do not cover something, say so "
            "instead of guessing."
        )

    return mcp


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,  # never stdout with stdio transport
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()
    logger.info("Starting dev-assistant MCP server; notes dir: %s", settings.notes_dir)
    create_server(settings).run(transport="stdio")


if __name__ == "__main__":
    main()
