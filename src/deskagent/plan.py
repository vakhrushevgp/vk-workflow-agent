import json
import re
from collections.abc import Callable
from importlib.resources import files
from typing import TypedDict

from .errors import AgentError, Code


SCHEMA = json.loads(files(__package__).joinpath("plan.schema.json").read_text(encoding="utf-8"))
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.(?:txt|md)")
MAX_FILE_BYTES = 4096
MAX_REQUEST_BYTES = 8192
TOOLS = ("git_status", "create_file", "github_issues")
SUPPORTED = (
    "Доступно: статус локального Git, создание .txt/.md в deskagent-out "
    "и открытые GitHub Issues выбранного репозитория, в том числе назначенные вам."
)


class Step(TypedDict):
    tool: str
    args: dict


class Plan(TypedDict):
    steps: list[Step]


def check_request(request: str) -> None:
    try:
        size = len(request.encode("utf-8"))
    except UnicodeEncodeError:
        raise AgentError(Code.BAD_REQUEST, "Запрос должен быть допустимым текстом UTF-8.") from None
    if not request.strip() or size > MAX_REQUEST_BYTES:
        raise AgentError(Code.BAD_REQUEST, f"Введите непустой запрос до {MAX_REQUEST_BYTES} байт.")


def _unique_object(pairs: list[tuple]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _invalid_constant(_: str) -> None:
    raise ValueError("non-JSON constant")


def parse_plan(content: str) -> Plan:
    try:
        plan = json.loads(content, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise AgentError(Code.INVALID_PLAN, "Модель вернула некорректный JSON плана.") from None

    if not isinstance(plan, dict) or set(plan) != {"steps"}:
        raise AgentError(Code.INVALID_PLAN, "План должен содержать только поле steps.")
    steps = plan["steps"]
    if not isinstance(steps, list) or len(steps) > 3:
        raise AgentError(Code.INVALID_PLAN, "Поле steps должно быть массивом из 0–3 шагов.")

    for index, step in enumerate(steps, 1):
        try:
            _validate_step(step)
        except ValueError as error:
            raise AgentError(Code.INVALID_PLAN, f"Шаг {index}: {error}") from None
    return plan


def _validate_step(step: object) -> None:
    if not isinstance(step, dict) or set(step) != {"tool", "args"}:
        raise ValueError("ожидаются только поля tool и args.")
    tool, args = step["tool"], step["args"]
    if tool not in TOOLS:
        raise ValueError("неизвестное действие.")
    if not isinstance(args, dict):
        raise ValueError("args должен быть объектом.")
    if tool == "git_status" and args:
        raise ValueError("git_status не принимает аргументы.")
    if tool == "github_issues":
        if set(args) != {"assigned_to_me"} or type(args["assigned_to_me"]) is not bool:
            raise ValueError("github_issues ожидает только логическое поле assigned_to_me.")
    if tool == "create_file":
        validate_file_args(args)


def validate_file_args(args: dict) -> None:
    if set(args) != {"filename", "text"}:
        raise ValueError("create_file ожидает поля filename и text.")
    filename, content = args["filename"], args["text"]
    if not isinstance(filename, str) or not FILENAME.fullmatch(filename):
        raise ValueError("filename должен быть простым именем .txt или .md без пути.")
    if not isinstance(content, str):
        raise ValueError("text должен быть строкой.")
    try:
        size = len(content.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("text должен быть допустимым текстом UTF-8.") from None
    if size > MAX_FILE_BYTES:
        raise ValueError(f"text превышает {MAX_FILE_BYTES} байт UTF-8.")


_ISSUE_WORDS = re.compile(r"\b(?:issues?|задач[а-яё]*|тикет[а-яё]*)\b", re.IGNORECASE)
_SPRINT_WORDS = re.compile(r"\b(?:sprints?|спринт[а-яё]*)\b(?![.-][\w])", re.IGNORECASE)
_FILE_LITERAL = re.compile(
    r"""\b(?:текст(?:ом)?|строк[уаой]|содержим[а-яё]+|в точности|дословно|text)
         \s*[:=]?\s*(?:«[^»]*»|"[^"]*"|'[^']*')""",
    re.IGNORECASE | re.VERBOSE,
)
_FILE_WORDS = re.compile(r"\b(?:созда(?:й(?:те)?|ть)|запиши|записать|create|write)\b", re.IGNORECASE)
_FILE_PATH = re.compile(r"[/\\][^\s«»\"'<>;,]*\.(?:txt|md)\b", re.IGNORECASE)
_OTHER_ACTION = re.compile(
    r"\b(?:отправь|перешли|опубликуй|удали|перезапиши|переименуй|закоммить)\b",
    re.IGNORECASE,
)
_REPO_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?"
_REPO_NAME = r"[A-Za-z0-9_.-]{1,100}"
REPO = re.compile(rf"{_REPO_OWNER}/{_REPO_NAME}")
_EXPLICIT_REPO = re.compile(
    rf"(?<![\w/.-])(?:https?://)?(?:github\.com/)?({_REPO_OWNER}/{_REPO_NAME})(?![\w.-])",
    re.IGNORECASE,
)


def valid_repo(repo: str) -> bool:
    return REPO.fullmatch(repo) is not None and repo.split("/")[1] not in {".", ".."}


def enforce_scope(request: str, plan: Plan, configured_repo: Callable[[], str]) -> None:
    """Проверить явные ограничения запроса до запуска первого шага."""
    instructions = _FILE_LITERAL.sub("", request)
    if _SPRINT_WORDS.search(instructions):
        raise AgentError(Code.UNSUPPORTED, f"Действие со спринтами недоступно. {SUPPORTED}")
    tools = {step["tool"] for step in plan["steps"]}
    if ("create_file" in tools or _FILE_WORDS.search(instructions)) and _FILE_PATH.search(instructions):
        raise AgentError(Code.UNSUPPORTED, f"Для файла укажите простое имя без пути. {SUPPORTED}")
    if "github_issues" in tools or _ISSUE_WORDS.search(instructions):
        matches = list(_EXPLICIT_REPO.finditer(instructions))
        repo = configured_repo().casefold() if matches else ""
        for match in matches:
            target = match[1].casefold()
            if repo not in {target, target.rstrip(".")}:
                raise AgentError(Code.UNSUPPORTED, f"Запрошен другой репозиторий. {SUPPORTED}")
    if not tools or _OTHER_ACTION.search(instructions):
        raise AgentError(Code.UNSUPPORTED, f"Запрос целиком недоступен. {SUPPORTED}")
