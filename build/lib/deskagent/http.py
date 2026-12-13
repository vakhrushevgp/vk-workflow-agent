import http.client
import json
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic

from .errors import AgentError, Code


def auth_header(key: str, variable: str) -> dict[str, str]:
    if not key.isascii() or any(not 33 <= ord(char) <= 126 for char in key):
        raise AgentError(Code.API_AUTH, f"Проверьте формат {variable}.")
    return {"Authorization": f"Bearer {key}"}


def request_json(
    service: str,
    host: str,
    method: str,
    path: str,
    headers: dict[str, str],
    *,
    timeout: float,
    max_bytes: int,
    body: bytes | None = None,
) -> tuple[object, dict[str, str]]:
    """Установить HTTPS-соединение напрямую и ограничить время ожидания целиком."""
    result = SimpleQueue()
    deadline = monotonic() + timeout

    def request() -> None:
        connection = http.client.HTTPSConnection(host, timeout=timeout)
        try:
            connection.connect()
            _check_time(service, deadline)
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                _check_status(service, response)
                value = _read_json(service, response, max_bytes, deadline)
                response_headers = {"link": ", ".join(response.headers.get_all("Link", []))}
                result.put((value, response_headers))
        except AgentError as error:
            result.put(error)
        except TimeoutError:
            result.put(AgentError(Code.API_TIMEOUT, f"{service}: истекло время ожидания ответа."))
        except (OSError, http.client.HTTPException):
            result.put(AgentError(Code.API_NETWORK, f"{service}: ошибка соединения или TLS."))
        finally:
            connection.close()

    Thread(target=request, daemon=True).start()
    try:
        value = result.get(timeout=max(0, deadline - monotonic()))
    except Empty:
        raise AgentError(Code.API_TIMEOUT, f"{service}: истекло время ожидания ответа.") from None
    if isinstance(value, AgentError):
        raise value
    return value


def _check_time(service: str, deadline: float) -> None:
    if monotonic() >= deadline:
        raise AgentError(Code.API_TIMEOUT, f"{service}: истекло время ожидания ответа.")


def _check_status(service: str, response: http.client.HTTPResponse) -> None:
    status = response.status
    if status == 200:
        return
    if status == 429 or (
        status == 403
        and (response.getheader("X-RateLimit-Remaining") == "0" or response.getheader("Retry-After"))
    ):
        raise AgentError(Code.API_RATE_LIMIT, f"{service}: исчерпан лимит API (HTTP {status}).")
    if status in {401, 403}:
        raise AgentError(Code.API_AUTH, f"{service}: проверьте токен и его права (HTTP {status}).")
    if status == 404 and service == "GitHub":
        raise AgentError(
            Code.API_NOT_FOUND, "GitHub: ресурс недоступен (HTTP 404). Проверьте репозиторий и права."
        )
    raise AgentError(Code.API_HTTP, f"{service}: неожиданный статус HTTP {status}.")


def _read_json(
    service: str, response: http.client.HTTPResponse, max_bytes: int, deadline: float
) -> object:
    expected_length = response.length
    exceeded = AgentError(Code.API_RESPONSE_LIMIT, f"{service}: ответ превышает {max_bytes} байт.")
    if expected_length is not None and expected_length > max_bytes:
        raise exceeded
    data = bytearray()
    while True:
        _check_time(service, deadline)
        chunk = response.read1(min(65536, max_bytes + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > max_bytes:
            raise exceeded
    if expected_length is not None and len(data) != expected_length:
        raise AgentError(Code.API_RESPONSE, f"{service}: получен неполный ответ.")
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise AgentError(Code.API_RESPONSE, f"{service}: ответ не является JSON в UTF-8.") from None
