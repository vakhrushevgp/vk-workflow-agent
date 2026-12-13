import os
import re
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlencode

from .errors import AgentError, Code
from .github_auth import token_from_gh
from .http import auth_header, request_json
from .local import origin_url
from .plan import valid_repo


PER_PAGE = 50
MAX_PAGES = 10
_NEXT = re.compile(r'<[^>]+>\s*;\s*rel\s*=\s*(?:"next"|next)(?=\s*(?:[,;]|$))', re.IGNORECASE)
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_ORIGIN = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^\s]+)", re.I)
_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "deskagent/1.0",
    "X-GitHub-Api-Version": "2022-11-28",
}


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    url: str


@dataclass(frozen=True)
class IssueList:
    issues: list[Issue]
    limited: bool


def configured_repo() -> str:
    repo = os.environ.get("DESKAGENT_REPO", "").strip()
    if not repo:
        origin = _ORIGIN.fullmatch(origin_url())
        repo = origin[1].removesuffix(".git") if origin else ""
    if not valid_repo(repo):
        raise AgentError(
            Code.BAD_REPO, "Запустите CLI в клоне с GitHub origin или укажите DESKAGENT_REPO в формате owner/repo."
        )
    return repo


def list_open(assigned_to_me: bool) -> IssueList:
    repo = configured_repo()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if assigned_to_me and not token:
        token = token_from_gh()
    try:
        return _list_open(repo, assigned_to_me, token)
    except AgentError as error:
        if token or error.code != Code.API_NOT_FOUND:
            raise
    return _list_open(repo, assigned_to_me, token_from_gh())


def _list_open(repo: str, assigned_to_me: bool, token: str) -> IssueList:
    headers = {**_HEADERS, **auth_header(token, "GITHUB_TOKEN")} if token else _HEADERS
    deadline = monotonic() + 30

    def get(path: str) -> tuple[object, dict[str, str]]:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise AgentError(Code.API_TIMEOUT, "GitHub: истекло время получения Issues.")
        return request_json(
            "GitHub", "api.github.com", "GET", path, headers,
            timeout=min(remaining, 8), max_bytes=2 * 1024 * 1024,
        )

    params = {"state": "open", "per_page": str(PER_PAGE), "sort": "created", "direction": "desc"}
    if assigned_to_me:
        profile, _ = get("/user")
        login = profile.get("login") if isinstance(profile, dict) else None
        if not isinstance(login, str) or not _LOGIN.fullmatch(login):
            raise AgentError(Code.API_RESPONSE, "GitHub: в ответе /user отсутствует корректный логин.")
        params["assignee"] = login

    issues: dict[int, Issue] = {}
    for page in range(1, MAX_PAGES + 1):
        query = urlencode({**params, "page": page})
        entries, response_headers = get(f"/repos/{repo}/issues?{query}")
        if not isinstance(entries, list) or len(entries) > PER_PAGE:
            raise AgentError(Code.API_RESPONSE, "GitHub: некорректная страница Issues.")
        for entry in entries:
            if not isinstance(entry, dict):
                raise AgentError(Code.API_RESPONSE, "GitHub: некорректная запись Issues.")
            if "pull_request" in entry:
                continue
            number, title = entry.get("number"), entry.get("title")
            if type(number) is not int or number < 1 or not isinstance(title, str):
                raise AgentError(Code.API_RESPONSE, "GitHub: отсутствует номер или заголовок Issue.")
            issues.setdefault(number, Issue(number, title, f"https://github.com/{repo}/issues/{number}"))
        if not _NEXT.search(response_headers.get("link", "")):
            return IssueList(list(issues.values()), limited=False)
    return IssueList(list(issues.values()), limited=True)
