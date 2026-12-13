from collections.abc import Callable
from pathlib import Path
from time import perf_counter_ns

from . import github, llm, local
from .errors import AgentError, Code
from .metrics import Metrics, elapsed_ms
from .plan import Plan, check_request, enforce_scope, parse_plan


Result = local.GitStatus | github.IssueList | str


def make_plan(request: str, variant: str, metrics: Metrics) -> Plan:
    start = perf_counter_ns()
    usage = {}
    error = None
    try:
        check_request(request)
        completion = llm.complete(request, variant)
        usage = completion.usage
        plan = parse_plan(llm.plan_content(completion))
        enforce_scope(request, plan, github.configured_repo)
        return plan
    except AgentError as failure:
        error = failure.code
        raise
    except KeyboardInterrupt:
        error = Code.INTERRUPTED
        raise
    finally:
        metrics.record("planning", elapsed_ms(start), error=error, usage=usage)


def execute(
    plan: Plan,
    project: Path,
    metrics: Metrics,
    confirm: Callable[[str], bool],
    show: Callable[[Result], None],
) -> None:
    handlers = {
        "git_status": lambda: local.git_status(project),
        "create_file": lambda **args: local.create_file(project, confirm=confirm, **args),
        "github_issues": github.list_open,
    }
    for index, step in enumerate(plan["steps"], 1):
        tool = step["tool"]
        start = perf_counter_ns()
        error = None
        try:
            result = handlers[tool](**step["args"])
        except AgentError as failure:
            error = failure.code
            raise
        except KeyboardInterrupt:
            error = Code.INTERRUPTED
            raise
        finally:
            metrics.record("tool", elapsed_ms(start), step=index, tool=tool, error=error)
        show(result)
