# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

A stdio MCP server ("dev-assistant") in Python, built on the official MCP Python SDK **v2** (`mcp>=2.3`). In v2, `FastMCP` was renamed `MCPServer`: import it as `from mcp.server import MCPServer`. `mcp.server.fastmcp` raises `ModuleNotFoundError`, so don't use v1 examples. When unsure about an SDK API, read the installed source under `.venv/Lib/site-packages/mcp/` instead of relying on memory.

## Commands (Windows; use the venv interpreter directly, no activation needed)

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"                 # install (editable) + test deps
.\.venv\Scripts\python.exe -m pytest -q                                # all tests
.\.venv\Scripts\python.exe -m pytest tests/test_notes.py::test_list_notes   # single test
.\.venv\Scripts\python.exe -m pytest -k traversal                      # by keyword
.\.venv\Scripts\python.exe -m dev_assistant.server                     # run server on stdio (blocks waiting for JSON-RPC)
claude mcp list                                                        # check the registered "dev-assistant" server connects
```

No linter or formatter is configured. pytest runs with `asyncio_mode = "auto"`, so async tests need no decorator.

## Architecture

The layers are deliberately separated, so business logic can be tested without MCP:

- `notes.py` (`NotesStore`) and `github.py` (`GitHubClient`) are plain Python and know nothing about MCP. They raise domain exceptions (`NotesError` subclasses, `GitHubError`) whose messages are written to be shown to the model.
- `server.py`: `create_server(settings, github=None)` is a **factory**: it builds an `MCPServer` and registers tools, resources and the prompt as closures over the store and client. It turns domain errors into `ToolError` (tools) or `ResourceError` (resources), so the client gets `is_error=True` plus the message. Any other exception reaches the model only as a generic "Error executing tool". `main()` is the stdio entry point.
- `config.py`: everything comes from env vars (`NOTES_DIR`, `GITHUB_TOKEN`, `HTTP_TIMEOUT`).

Tests mirror the layers:
- `test_notes.py` / `test_github.py` are unit tests. GitHub is faked with `httpx.MockTransport` via the injectable `transport=` argument, so there is no real network.
- `test_server.py` uses `mcp.Client(server)` (in-process), plus one test that starts the server as a real stdio subprocess (`StdioServerParameters`). That test guards against anything being written to stdout.

## Invariants to keep

- **Never write to stdout** in server code (no `print`). stdout is the JSON-RPC channel, so logging goes to stderr.
- **All file access goes through `NotesStore._safe_path()`**. It resolves the path, including `..` and symlinks, and requires it to stay inside the notes root. New file operations must use it, and titles must go through `slugify()`. `add_note` uses open mode `"x"` (never overwrite).
- File I/O is always `encoding="utf-8"`, because the Windows default codepage would garble notes.
- The model only sees tool names, docstrings and `Annotated[..., Field(description=...)]` schemas. Every tool argument must have a description: `test_lists_capabilities` enforces this. Set `ToolAnnotations` hints (read-only, destructive, open-world) on new tools.
- GitHub `owner`/`repo` are validated by regex before any request, which also prevents URL path injection. Keep the timeouts on `httpx.AsyncClient`.

## Workflow

The remote is `origin` → https://github.com/IvanKostyukevych/MCP_server (private), branch `main`. After every change: run the tests, commit with a clear message, and `git push origin main`.
