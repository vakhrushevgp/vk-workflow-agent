from enum import StrEnum


class Code(StrEnum):
    BAD_REQUEST = "bad_request"
    MISSING_GROQ_KEY = "missing_groq_key"
    MISSING_GITHUB_TOKEN = "missing_github_token"
    GITHUB_LOGIN = "github_login"
    BAD_REPO = "bad_repo"
    API_AUTH = "api_auth"
    API_RATE_LIMIT = "api_rate_limit"
    API_NOT_FOUND = "api_not_found"
    API_HTTP = "api_http"
    API_TIMEOUT = "api_timeout"
    API_NETWORK = "api_network"
    API_RESPONSE = "api_response"
    API_RESPONSE_LIMIT = "api_response_limit"
    INVALID_PLAN = "invalid_plan"
    UNSUPPORTED = "unsupported"
    GIT_UNAVAILABLE = "git_unavailable"
    GIT_TIMEOUT = "git_timeout"
    GIT_FAILED = "git_failed"
    FILE_CONFIRMATION = "file_confirmation"
    FILE_EXISTS = "file_exists"
    FILE_IO = "file_io"
    METRICS_IO = "metrics_io"
    INTERRUPTED = "interrupted"


class AgentError(Exception):
    """Сообщение для терминала и нормализованный код для метрик."""

    def __init__(self, code: Code, message: str):
        super().__init__(message)
        self.code = code
