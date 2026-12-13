import os
import stat
import sys
from pathlib import Path

from .errors import AgentError, Code


def groq_key() -> str:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if key:
        return key

    config_home = os.environ.get("XDG_CONFIG_HOME")
    config = Path(config_home) if config_home and Path(config_home).is_absolute() else Path.home() / ".config"
    directories = [config / "deskagent"]
    managed = os.environ.get("DESKAGENT_GROQ_KEY_DIR")
    if managed and Path(managed).is_absolute():
        directories.insert(0, Path(managed))

    # При установке в .venv рядом с checkout ключ доступен из любого рабочего дерева.
    if sys.prefix != sys.base_prefix:
        source_root = Path(sys.prefix).parent
        if (source_root / "src" / "deskagent" / "llm.py").is_file():
            directories.append(source_root)
    package = Path(__file__).resolve().parent
    if package.parent.name == "src":
        directories.append(package.parent.parent)

    for directory in directories:
        for name in ("groq_api_key", "GROQ_API_KEY"):
            try:
                fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                continue
            except OSError:
                raise AgentError(Code.MISSING_GROQ_KEY, "Не удалось открыть ключ встроенного Groq.") from None
            try:
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    data = os.read(fd, 4097)
                    key = data.decode("ascii").strip()
                    if key and len(data) <= 4096:
                        return key
            except (OSError, UnicodeError):
                pass
            finally:
                os.close(fd)
            raise AgentError(Code.MISSING_GROQ_KEY, "Файл ключа встроенного Groq пуст или повреждён.")

    raise AgentError(
        Code.MISSING_GROQ_KEY,
        "Ключ Groq для этой установки не подготовлен. Обратитесь к владельцу приложения.",
    )
