import argparse
import json
import sys
from pathlib import Path

from . import github, local, llm
from .errors import AgentError
from .metrics import Metrics
from .orchestrator import Result, execute, make_plan
from .plan import SUPPORTED
from .terminal import safe_text


class TerminalParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error(safe_text(message))


def _confirm(filename: str) -> bool:
    target = safe_text(f"{local.OUTPUT_DIR}/{filename}")
    if not sys.stdin.isatty():
        print(f"Создание {target} требует подтверждения с терминала.", file=sys.stderr)
        return False
    try:
        return input(f"Создать {target}? [да/Н] ").strip().casefold() in {"да", "yes", "y"}
    except EOFError:
        return False


def _show(result: Result) -> None:
    if isinstance(result, local.GitStatus):
        print("Статус Git")
        for line in result.lines:
            print(safe_text(line))
        if result.limited:
            print(f"Показаны первые {local.MAX_STATUS_LINES} строк статуса.")
    elif isinstance(result, str):
        print(f"Создан файл {safe_text(local.OUTPUT_DIR + '/' + result)}")
    else:
        print(f"Открытых Issues получено: {len(result.issues)}")
        for issue in result.issues:
            print(safe_text(f"#{issue.number} {issue.title}  {issue.url}"))
        if result.limited:
            limit = github.MAX_PAGES * github.PER_PAGE
            print(f"Список ограничен первыми {limit} записями GitHub, включая pull requests.")


def main(argv: list[str] | None = None) -> int:
    parser = TerminalParser(prog="deskagent", description=SUPPORTED)
    parser.add_argument("request", metavar="ЗАПРОС", help="задача на естественном языке")
    parser.add_argument("--dry-run", action="store_true", help="показать проверенный план без действий")
    parser.add_argument("--prompt", choices=llm.VARIANTS, default="A", help="вариант промпта (по умолчанию A)")
    args = parser.parse_args(argv)
    try:
        metrics = Metrics(args.prompt)
        plan = make_plan(args.request, args.prompt, metrics)
        if args.dry_run:
            print(safe_text(json.dumps(plan, ensure_ascii=False, indent=2), multiline=True))
        else:
            execute(plan, Path.cwd(), metrics, _confirm, _show)
    except AgentError as error:
        print(f"Ошибка: {safe_text(str(error))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nВыполнение прервано.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 1
    return 0
