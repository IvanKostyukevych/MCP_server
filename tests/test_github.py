"""GitHub client tests. No real network: httpx.MockTransport fakes the API."""

import httpx
import pytest

from dev_assistant.github import GitHubClient, GitHubError, validate_repo_ref

REPO_JSON = {
    "full_name": "octo/hello",
    "description": "Hello repo",
    "html_url": "https://github.com/octo/hello",
    "stargazers_count": 42,
    "forks_count": 7,
    "open_issues_count": 3,
    "default_branch": "main",
    "language": "Python",
    "archived": False,
    "pushed_at": "2026-11-30T10:00:00Z",
}
COMMITS_JSON = [
    {
        "sha": "abcdef1234567890",
        "commit": {
            "message": "Fix bug\n\nlong body",
            "author": {"name": "Octo Cat", "date": "2026-11-30T09:00:00Z"},
        },
    }
]


def make_client(handler, **kwargs) -> GitHubClient:
    return GitHubClient(transport=httpx.MockTransport(handler), **kwargs)


def ok_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/repos/octo/hello":
        return httpx.Response(200, json=REPO_JSON)
    if request.url.path == "/repos/octo/hello/commits":
        assert request.url.params["per_page"] == "1"
        assert request.url.params["sha"] == "main"
        return httpx.Response(200, json=COMMITS_JSON)
    return httpx.Response(404)


async def test_get_repo_info_success():
    info = await make_client(ok_handler).get_repo_info("octo", "hello")
    assert info.stars == 42
    assert info.open_issues == 3
    assert info.last_commit is not None
    assert info.last_commit.sha == "abcdef123456"
    assert info.last_commit.message == "Fix bug"
    assert info.last_commit.author == "Octo Cat"


async def test_sends_token_only_when_configured():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return ok_handler(request)

    await make_client(handler).get_repo_info("octo", "hello")
    assert seen["auth"] is None
    await make_client(handler, token="t0k3n").get_repo_info("octo", "hello")
    assert seen["auth"] == "Bearer t0k3n"


async def test_empty_repo_has_no_last_commit():
    def handler(request):
        if request.url.path.endswith("/commits"):
            return httpx.Response(409, json={"message": "Git Repository is empty."})
        return httpx.Response(200, json=REPO_JSON)

    info = await make_client(handler).get_repo_info("octo", "hello")
    assert info.last_commit is None


async def test_not_found():
    with pytest.raises(GitHubError, match="not found"):
        await make_client(lambda r: httpx.Response(404)).get_repo_info("octo", "missing")


async def test_rate_limited():
    def handler(request):
        return httpx.Response(
            403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1700000000"}
        )

    with pytest.raises(GitHubError, match="rate limit.*GITHUB_TOKEN"):
        await make_client(handler).get_repo_info("octo", "hello")


async def test_server_error():
    with pytest.raises(GitHubError, match="unavailable"):
        await make_client(lambda r: httpx.Response(502)).get_repo_info("octo", "hello")


async def test_timeout():
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(GitHubError, match="did not respond within 3s"):
        await make_client(handler, timeout=3).get_repo_info("octo", "hello")


async def test_network_error():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(GitHubError, match="Network error"):
        await make_client(handler).get_repo_info("octo", "hello")


async def test_invalid_json():
    with pytest.raises(GitHubError, match="unexpected response"):
        await make_client(lambda r: httpx.Response(200, content=b"<html>")).get_repo_info(
            "octo", "hello"
        )


@pytest.mark.parametrize(
    ("owner", "repo"),
    [
        ("", "hello"),
        ("octo", ""),
        ("-octo", "hello"),
        ("oc--to", "hello"),
        ("a" * 40, "hello"),
        ("octo/../..", "hello"),
        ("octo", "../../users"),
        ("octo", ".."),
        ("octo", "hello?x=1"),
        ("octo", "hel lo"),
    ],
)
async def test_invalid_names_rejected_before_any_request(owner, repo):
    def handler(request):  # pragma: no cover
        pytest.fail("no HTTP request should be made for invalid input")

    with pytest.raises(GitHubError, match="Invalid"):
        await make_client(handler).get_repo_info(owner, repo)


def test_validate_strips_whitespace():
    assert validate_repo_ref(" octo ", " hello.py ") == ("octo", "hello.py")
