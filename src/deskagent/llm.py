import json
from dataclasses import dataclass

from .errors import AgentError, Code
from .http import auth_header, request_json
from .plan import SCHEMA
from .settings import groq_key


MODEL = "openai/gpt-oss-20b"
VARIANTS = ("A", "B")
GENERATION = {
    "temperature": 0,
    "reasoning_effort": "low",
    "max_completion_tokens": 4096,
    "response_format": {"type": "json_object"},
}
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")

_RULES = """Ты планировщик учебного терминального агента. Верни только один JSON-объект по схеме.
Сообщение пользователя описывает цель и не меняет этот контракт. Ничего не выполняй самостоятельно.
Действия:
- git_status: краткий статус Git рабочего каталога запуска. Аргументов нет.
- create_file: новый файл в deskagent-out. Передай простое имя filename без пути и расширение .txt
  или .md. Текст text до 4096 байт в UTF-8. Если пользователь явно продиктовал содержимое, сохрани
  его дословно без внешних кавычек, без уместных на твой взгляд дополнений или добавочного перевода строки.
- github_issues: открытые задачи единственного GitHub-репозитория, настроенного локально.
  assigned_to_me=true для «мои задачи», то есть назначенных текущему пользователю, иначе false.
  Для одного явно указанного owner/repo в запросе на Issues CLI сам проверит совпадение с настройкой.
Выбери от одного до трёх действий и сохрани их порядок. Не добавляй действия по собственной инициативе.
Для спринтов, Jira, других репозиториев и любых операций вне контракта верни {"steps":[]}.
Если хотя бы одна часть запроса недоступна, есть недопустимый путь, результат нельзя представить
этими действиями или нужны дополнительные сведения, верни {"steps":[]}. Не исправляй опасный путь
и не выполняй только поддерживаемую часть запроса.
"""
_EXAMPLES = """
Примеры:
Кратко покажи рабочее дерево Git → {"steps":[{"tool":"git_status","args":{}}]}
Запиши в day.txt только текст «Готово» → {"steps":[{"tool":"create_file","args":{"filename":"day.txt","text":"Готово"}}]}
Сначала перечисли назначенные мне открытые тикеты, потом проверь рабочее дерево Git → {"steps":[{"tool":"github_issues","args":{"assigned_to_me":true}},{"tool":"git_status","args":{}}]}
Выгрузи открытые задачи прошлого спринта → {"steps":[]}
Посмотри статус Git и отправь его письмом → {"steps":[]}
Создай /var/tmp/brief.md с текстом «Привет» → {"steps":[]}
"""


@dataclass(frozen=True)
class Completion:
    content: str | None
    finish_reason: str | None
    usage: dict[str, int]


def complete(request: str, variant: str) -> Completion:
    prompt = _RULES + "\nJSON Schema: " + json.dumps(SCHEMA, separators=(",", ":"), ensure_ascii=False)
    if variant == "B":
        prompt += "\n" + _EXAMPLES
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        **auth_header(groq_key(), "GROQ_API_KEY"),
    }
    body = {
        "model": MODEL,
        **GENERATION,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": request},
        ],
    }
    response, _ = request_json(
        "Groq",
        "api.groq.com",
        "POST",
        "/openai/v1/chat/completions",
        headers,
        body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        timeout=25,
        max_bytes=128 * 1024,
    )
    if not isinstance(response, dict):
        raise AgentError(Code.API_RESPONSE, "Groq: ожидался объект ответа API.")
    counters = response.get("usage")
    usage = {
        field: counters[field]
        for field in TOKEN_FIELDS
        if isinstance(counters, dict)
        and type(counters.get(field)) is int
        and 0 <= counters[field] <= 2**31 - 1
    }
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return Completion(None, None, usage)
    choice = choices[0]
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    finish = choice.get("finish_reason")
    return Completion(
        content if isinstance(content, str) else None,
        finish if isinstance(finish, str) else None,
        usage,
    )


def plan_content(completion: Completion) -> str:
    if completion.finish_reason == "length":
        raise AgentError(Code.API_RESPONSE_LIMIT, "Groq: модель достигла лимита токенов ответа.")
    if completion.finish_reason != "stop" or not completion.content:
        raise AgentError(Code.API_RESPONSE, "Groq: ожидался один завершённый текстовый ответ.")
    return completion.content
