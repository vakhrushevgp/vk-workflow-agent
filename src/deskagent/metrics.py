import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter_ns
from uuid import uuid4

from .errors import AgentError, Code
from .llm import MODEL, TOKEN_FIELDS


def elapsed_ms(start: int) -> float:
    return round((perf_counter_ns() - start) / 1_000_000, 3)


def metrics_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local" / "state"
    return base / "deskagent" / "metrics.jsonl"


class Metrics:
    def __init__(self, variant: str):
        self.variant = variant
        self.run_id = uuid4().hex
        self.path = metrics_path()

    def record(
        self,
        phase: str,
        duration_ms: float,
        *,
        error: Code | None = None,
        usage: dict[str, int] | None = None,
        step: int | None = None,
        tool: str | None = None,
    ) -> None:
        event = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "phase": phase,
            "model": MODEL,
            "prompt_variant": self.variant,
            "duration_ms": duration_ms,
            "status": "ok" if error is None else "error",
        }
        if error is not None:
            event["error_code"] = error.value
        if step is not None:
            event.update(step=step, tool=tool)
        if usage:
            event.update({field: usage[field] for field in TOKEN_FIELDS if field in usage})
        self._append((json.dumps(event, separators=(",", ":")) + "\n").encode("ascii"))

    def _append(self, data: bytes) -> None:
        try:
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(
                    self.path.name,
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    info = os.fstat(fd)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                        or info.st_uid != os.getuid()
                        or info.st_mode & 0o077
                    ):
                        raise OSError("unsafe metrics file")
                    if os.write(fd, data) != len(data):
                        raise OSError("short append")
                finally:
                    os.close(fd)
            finally:
                os.close(directory)
        except OSError:
            raise AgentError(
                Code.METRICS_IO,
                "Не удалось записать метрики. Проверьте права на каталог XDG_STATE_HOME и файл metrics.jsonl.",
            ) from None
