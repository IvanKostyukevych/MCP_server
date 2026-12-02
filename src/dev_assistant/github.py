"""Minimal async client for the public GitHub REST API."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

import httpx

API_URL = "https://api.github.com"

# GitHub rules: owner = 1-39 alphanumerics or single hyphens, not starting with '-'.
# Validating strictly also prevents path injection into the API URL (e.g. "a/../../x").
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class GitHubError(Exception):
    """Expected, user-facing GitHub failure."""


@dataclass(frozen=True)
class LastCommit:
    sha: str
    message: str
    author: str | None
    date: str | None


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    description: str | None
    html_url: str
    stars: int
    forks: int
    open_issues: int  # NB: GitHub counts open pull requests here too
    default_branch: str
    language: str | None
    archived: bool
    pushed_at: str | None
    last_commit: LastCommit | None

    def to_dict(self) -> dict:
        return asdict(self)


def validate_repo_ref(owner: str, repo: str) -> tuple[str, str]:
    owner, repo = (owner or "").strip(), (repo or "").strip()
    if not _OWNER_RE.fullmatch(owner) or "--" in owner:
        raise GitHubError(f"Invalid GitHub owner name: {owner!r}.")
    if not _REPO_RE.fullmatch(repo) or repo in {".", ".."}:
        raise GitHubError(f"Invalid GitHub repository name: {repo!r}.")
    return owner, repo


class GitHubClient:
    def __init__(
        self,
        token: str | None = None,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,  # injectable for tests
        base_url: str = API_URL,
    ) -> None:
        self._token = token
        self._timeout = timeout
        self._transport = transport
        self._base_url = base_url

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "dev-assistant-mcp",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers(),
            # Without a timeout a hung connection would block the tool call forever.
            timeout=httpx.Timeout(self._timeout, connect=5.0),
            transport=self._transport,
            follow_redirects=True,  # renamed repos answer with 301
        )

    @staticmethod
    def _raise_for_status(resp: httpx.Response, what: str) -> None:
        if resp.is_success:
            return
        status = resp.status_code
        if status == 404:
            raise GitHubError(f"{what} not found (or it is private).")
        if status == 401:
            raise GitHubError("GitHub rejected the token (401). Check GITHUB_TOKEN.")
        if status in (403, 429) and (
            resp.headers.get("x-ratelimit-remaining") == "0" or status == 429
        ):
            reset = resp.headers.get("x-ratelimit-reset")
            when = (
                datetime.fromtimestamp(int(reset), tz=timezone.utc).strftime("%H:%M UTC")
                if reset and reset.isdigit()
                else "later"
            )
            raise GitHubError(
                f"GitHub API rate limit exceeded; try again at {when}. "
                "Setting GITHUB_TOKEN raises the limit."
            )
        if status >= 500:
            raise GitHubError(f"GitHub is unavailable right now (HTTP {status}).")
        raise GitHubError(f"GitHub API error for {what} (HTTP {status}).")

    async def get_repo_info(self, owner: str, repo: str) -> RepoInfo:
        owner, repo = validate_repo_ref(owner, repo)
        what = f"Repository {owner}/{repo}"
        try:
            async with self._client() as client:
                resp = await client.get(f"/repos/{owner}/{repo}")
                self._raise_for_status(resp, what)
                data = resp.json()

                last_commit = None
                branch = data.get("default_branch")
                c_resp = await client.get(
                    f"/repos/{owner}/{repo}/commits", params={"sha": branch, "per_page": 1}
                )
                if c_resp.status_code == 409:  # empty repository: no commits yet
                    pass
                else:
                    self._raise_for_status(c_resp, f"Commits of {owner}/{repo}")
                    commits = c_resp.json()
                    if commits:
                        c = commits[0]
                        commit = c.get("commit") or {}
                        author = commit.get("author") or {}
                        msg = commit.get("message") or ""
                        last_commit = LastCommit(
                            sha=c.get("sha", "")[:12],
                            message=msg.splitlines()[0][:200] if msg else "",
                            author=author.get("name"),
                            date=author.get("date"),
                        )
        except httpx.TimeoutException:
            raise GitHubError(
                f"GitHub API did not respond within {self._timeout:.0f}s. Try again later."
            ) from None
        except httpx.RequestError as e:
            raise GitHubError(f"Network error talking to GitHub: {type(e).__name__}.") from None
        except ValueError:  # invalid JSON
            raise GitHubError("GitHub returned an unexpected response.") from None

        return RepoInfo(
            full_name=data.get("full_name", f"{owner}/{repo}"),
            description=data.get("description"),
            html_url=data.get("html_url", f"https://github.com/{owner}/{repo}"),
            stars=int(data.get("stargazers_count", 0)),
            forks=int(data.get("forks_count", 0)),
            open_issues=int(data.get("open_issues_count", 0)),
            default_branch=branch or "",
            language=data.get("language"),
            archived=bool(data.get("archived", False)),
            pushed_at=data.get("pushed_at"),
            last_commit=last_commit,
        )
