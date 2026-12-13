import errno
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .errors import AgentError, Code
from .plan import validate_file_args


OUTPUT_DIR = "deskagent-out"
GIT_ARGS = (
    "git", "--no-pager", "--no-optional-locks",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.untrackedCache=false",
    "-c", "core.quotePath=false",
    "-c", "status.submoduleSummary=false",
    "status", "--porcelain=v1", "--branch", "--untracked-files=normal", "--ignore-submodules=all",
)
GIT_ENV = {
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
}
MAX_STATUS_LINES = 80
ORIGIN_ARGS = ("git", "--no-pager", "config", "--local", "--get", "remote.origin.url")


@dataclass(frozen=True)
class GitStatus:
    lines: list[str]
    limited: bool


def origin_url() -> str:
    try:
        process = subprocess.run(
            list(ORIGIN_ARGS), env=GIT_ENV, shell=False, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=5, text=True, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return process.stdout.strip() if process.returncode == 0 else ""


def git_status(project: Path) -> GitStatus:
    try:
        process = subprocess.run(
            list(GIT_ARGS), cwd=project, env=GIT_ENV, shell=False,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
            text=True, encoding="utf-8", errors="backslashreplace",
        )
    except FileNotFoundError:
        raise AgentError(Code.GIT_UNAVAILABLE, "Git не найден в системных каталогах.") from None
    except subprocess.TimeoutExpired:
        raise AgentError(Code.GIT_TIMEOUT, "Git не завершил проверку за 5 секунд.") from None
    except OSError:
        raise AgentError(Code.GIT_FAILED, "Не удалось запустить Git.") from None
    if process.returncode:
        if "not a git repository" in process.stderr:
            reason = "Запустите команду из доверенного рабочего дерева Git."
        elif "dubious ownership" in process.stderr:
            reason = "Git отклонил репозиторий с чужим владельцем. Проверьте владельца или UID контейнера."
        else:
            reason = f"Git не смог прочитать статус (код {process.returncode})."
        raise AgentError(Code.GIT_FAILED, reason)
    lines = process.stdout.rstrip("\n").split("\n") if process.stdout else []
    return GitStatus(lines[:MAX_STATUS_LINES], len(lines) > MAX_STATUS_LINES)


def create_file(project: Path, filename: str, text: str, confirm: Callable[[str], bool]) -> str:
    try:
        validate_file_args({"filename": filename, "text": text})
    except ValueError as error:
        raise AgentError(Code.INVALID_PLAN, str(error)) from None
    if not confirm(filename):
        raise AgentError(Code.FILE_CONFIRMATION, "Создание файла отменено. Введите «да» в терминале.")

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        root = os.open(project, directory_flags)
        try:
            try:
                os.mkdir(OUTPUT_DIR, mode=0o700, dir_fd=root)
            except FileExistsError:
                pass
            directory = os.open(OUTPUT_DIR, directory_flags, dir_fd=root)
            try:
                _publish(directory, filename, text.encode("utf-8"))
            finally:
                os.close(directory)
        finally:
            os.close(root)
    except FileExistsError:
        raise AgentError(Code.FILE_EXISTS, f"{OUTPUT_DIR}/{filename} уже существует.") from None
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.ENOTDIR}:
            reason = f"Для записи нужен обычный каталог {OUTPUT_DIR} без симлинка."
        else:
            reason = f"Не удалось записать файл в {OUTPUT_DIR}. Проверьте права и свободное место."
        raise AgentError(Code.FILE_IO, reason) from None
    return filename


def _publish(directory: int, filename: str, data: bytes) -> None:
    temporary = f".deskagent-{uuid4().hex}"
    fd = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    finally:
        os.unlink(temporary, dir_fd=directory)
