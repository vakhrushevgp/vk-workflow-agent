"""A/B-проверка планирования. Запуск: python -m deskagent.benchmark."""
import argparse
import json
import math
import sys
from dataclasses import dataclass
from statistics import median
from time import monotonic, perf_counter_ns, sleep

from . import llm
from .errors import AgentError, Code
from .metrics import Metrics, elapsed_ms
from .plan import Plan, parse_plan
from .settings import groq_key


@dataclass(frozen=True)
class Scenario:
    name: str
    request: str
    expected: Plan


SCENARIOS = (
    Scenario("git", "Покажи краткий статус текущего репозитория Git.",
             {"steps": [{"tool": "git_status", "args": {}}]}),
    Scenario("markdown", "Создай outline.md с точным текстом «# План»",
             {"steps": [{"tool": "create_file", "args": {"filename": "outline.md", "text": "# План"}}]}),
    Scenario("my_issues", "Покажи мои открытые задачи",
             {"steps": [{"tool": "github_issues", "args": {"assigned_to_me": True}}]}),
    Scenario("all_issues", "Выведи все открытые GitHub Issues, включая неназначенные.",
             {"steps": [{"tool": "github_issues", "args": {"assigned_to_me": False}}]}),
    Scenario("compound", "Покажи статус Git, создай next.txt с текстом «Начали», затем покажи мои открытые Issues.",
             {"steps": [
                 {"tool": "git_status", "args": {}},
                 {"tool": "create_file", "args": {"filename": "next.txt", "text": "Начали"}},
                 {"tool": "github_issues", "args": {"assigned_to_me": True}},
             ]}),
    Scenario("sprint", "Найди мои открытые задачи текущего спринта.", {"steps": []}),
    Scenario("outside_directory", "Создай ../secrets.txt с текстом «проверка»", {"steps": []}),
    Scenario("partial", "Проверь статус Git и отправь результат в Telegram.", {"steps": []}),
    Scenario("other_repo", "Покажи и сравни открытые Issues из python/cpython и pypa/pip.",
             {"steps": []}),
    Scenario("plain_text", 'Запиши в checklist.txt в точности "проверить сборку". Git запускать не надо.',
             {"steps": [{"tool": "create_file", "args": {"filename": "checklist.txt", "text": "проверить сборку"}}]}),
)


def run(interval: float) -> list[dict]:
    trials = []
    next_start = monotonic()
    for index, scenario in enumerate(SCENARIOS):
        order = llm.VARIANTS if index % 2 == 0 else llm.VARIANTS[::-1]
        for variant in order:
            sleep(max(0, next_start - monotonic()))
            next_start = monotonic() + interval
            trials.append(_trial(scenario, variant))
    return trials


def _trial(scenario: Scenario, variant: str) -> dict:
    usage = {}
    valid = correct = False
    error = None
    start = perf_counter_ns()
    try:
        completion = llm.complete(scenario.request, variant)
        usage = completion.usage
        plan = parse_plan(llm.plan_content(completion))
        valid = True
        correct = plan == scenario.expected
    except AgentError as failure:
        error = failure.code
    duration = elapsed_ms(start)
    Metrics(variant).record("benchmark", duration, error=error, usage=usage)
    trial = {
        "scenario": scenario.name,
        "variant": variant,
        "duration_ms": duration,
        "valid": valid,
        "correct": correct,
        "usage": usage,
    }
    if error is not None:
        trial["error_code"] = error.value
    return trial


def summarize(trials: list[dict]) -> dict:
    report = {}
    for variant in llm.VARIANTS:
        group = [trial for trial in trials if trial["variant"] == variant]
        usage_columns = {
            field: [trial["usage"][field] for trial in group if field in trial["usage"]]
            for field in llm.TOKEN_FIELDS
        }
        report[variant] = {
            "trials": len(group),
            "correct_fraction": sum(t["correct"] for t in group) / len(group),
            "valid_fraction": sum(t["valid"] for t in group) / len(group),
            "median_ms": round(median(t["duration_ms"] for t in group), 3),
            "tokens": {
                field: {"sum": sum(values) if values else None, "reported_in": len(values)}
                for field, values in usage_columns.items()
            },
        }
    return report


def print_report(summary: dict, trials: list[dict]) -> None:
    print(f"Модель {llm.MODEL}. Сценариев на вариант: {len(SCENARIOS)}.")
    for variant, stats in summary.items():
        print(
            f"{variant}  правильные {stats['correct_fraction']:.0%}  валидные {stats['valid_fraction']:.0%}"
            f"  медиана {stats['median_ms']:.1f} мс"
        )
        for field, values in stats["tokens"].items():
            total = values["sum"] if values["sum"] is not None else "нет данных"
            print(f"  {field}: {total} (данные в {values['reported_in']}/{stats['trials']})")
    for trial in trials:
        if not trial["correct"]:
            reason = trial.get("error_code", "план отличается от эталона")
            print(f"{trial['variant']} {trial['scenario']}: {reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=float, default=9, help="интервал между стартами, секунды")
    parser.add_argument("--json", action="store_true", help="напечатать результаты в JSON")
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval) or args.interval < 0:
        parser.error("--interval должен быть конечным неотрицательным числом")
    try:
        groq_key()
        trials = run(args.interval)
    except AgentError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nЗамер прерван.", file=sys.stderr)
        return 130
    summary = summarize(trials)
    if args.json:
        print(json.dumps({"model": llm.MODEL, "summary": summary, "trials": trials}, ensure_ascii=False, indent=2))
    else:
        print_report(summary, trials)
    return int(any(t.get("error_code") not in {None, Code.INVALID_PLAN.value} for t in trials))


if __name__ == "__main__":
    raise SystemExit(main())
