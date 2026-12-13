import os
import shutil
import subprocess
import sys

from .errors import AgentError, Code
from .local import GIT_ENV


def token_from_gh() -> str:
    gh = shutil.which("gh", path=GIT_ENV["PATH"])
    if gh is None:
        raise AgentError(
            Code.MISSING_GITHUB_TOKEN,
            "Для входа в GitHub установите GitHub CLI (gh). На macOS с Homebrew: brew install gh.",
        )
    env = {key: value for key, value in os.environ.items() if key not in {"GROQ_API_KEY", "GH_DEBUG"}}
    token_args = [gh, "auth", "token", "--hostname", "github.com"]

    def saved_token() -> str:
        result = subprocess.run(
            token_args, env=env, shell=False, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=5, text=True, encoding="utf-8", errors="replace",
        )
        return result.stdout.strip() if result.returncode == 0 else ""

    try:
        if token := saved_token():
            return token
        if not sys.stdin.isatty():
            raise AgentError(
                Code.MISSING_GITHUB_TOKEN, "Для входа в GitHub запустите deskagent в интерактивном терминале."
            )
        print("Для этого запроса нужен доступ к GitHub. Открываю вход через GitHub CLI.", file=sys.stderr)
        result = subprocess.run(
            [gh, "auth", "login", "--hostname", "github.com", "--web", "--skip-ssh-key"],
            env=env, shell=False, timeout=900,
        )
        if result.returncode == 0 and (token := saved_token()):
            return token
    except subprocess.TimeoutExpired:
        raise AgentError(Code.GITHUB_LOGIN, "Истекло время ожидания входа в GitHub.") from None
    except OSError:
        raise AgentError(Code.GITHUB_LOGIN, "Не удалось запустить GitHub CLI.") from None
    raise AgentError(Code.GITHUB_LOGIN, "Вход в GitHub не завершён.")
