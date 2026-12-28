import os
import re
from collections.abc import Mapping
from typing import Any

import httpx

URL_VARIABLE = "FERRYMAN_URL"
KEY_VARIABLE = "FERRYMAN_API_KEY"
# Longer than the web image waits for the API (300 s, nginx.conf.template): given up on sooner, a
# save or a delete the server goes on with is reported as one that failed.
TIMEOUT_SECONDS = 330
CONNECT_TIMEOUT_SECONDS = 30


class ApiError(Exception):
    def __init__(
        self, message: str, status: int | None = None, detail: str | None = None, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        # The API's own words for a refusal, without ours around them.
        self.detail = detail
        # How long a refusal for asking too often says to wait, in seconds.
        self.retry_after = retry_after


class Api:
    def __init__(self, client: httpx.Client, key: str) -> None:
        # Visible ASCII only: httpx refuses any other header, with an error that quotes it.
        if not re.fullmatch(r"[\x21-\x7e]+", key):
            raise ApiError(f"{KEY_VARIABLE} is not an API key")
        self._client = client
        self._key = key

    @property
    def url(self) -> httpx.URL:
        return self._client.base_url

    def get(self, path: str) -> Any:
        return self._ask("GET", path)

    def post(self, path: str, body: dict) -> Any:
        return self._ask("POST", path, body)

    def patch(self, path: str, body: dict, *, params: dict | None = None) -> Any:
        return self._ask("PATCH", path, body, params)

    def delete(self, path: str) -> Any:
        return self._ask("DELETE", path)

    def get_list(self, path: str) -> list[dict]:
        rows = self.get(path)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ApiError(self._not_the_api())
        return rows

    def _not_the_api(self) -> str:
        return (
            f"{self.url} did not answer as the Ferryman API. "
            f"Set {URL_VARIABLE} to the API's address: behind the web image it ends in /api"
        )

    def _ask(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> Any:
        try:
            # The key rides on each request, never on the client: a client made for a test, or
            # one that followed a redirect, would carry it elsewhere.
            answer = self._client.request(
                method,
                path,
                json=body,
                params=params,
                headers={"Authorization": f"Bearer {self._key}"},
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            # An error about the request may quote its headers.
            raise ApiError(f"Could not reach {self.url}: {str(exc).replace(self._key, '***')}") from None
        if answer.is_redirect:
            raise ApiError(
                f"{self.url} redirects ({answer.status_code}) to {answer.headers.get('location')}; "
                f"set {URL_VARIABLE} to the API's own address",
                answer.status_code,
            )
        if answer.status_code >= 300:
            raise _refusal(answer)
        if answer.status_code == 204:
            return None
        try:
            return answer.json()
        except ValueError:
            raise ApiError(self._not_the_api()) from None


def _refusal(answer: httpx.Response) -> ApiError:
    said = f"The API refused {KEY_VARIABLE}" if answer.status_code == 401 else "The API refused"
    said += f" ({answer.status_code})"
    detail = _detail(answer)
    try:
        wait: float | None = float(answer.headers["retry-after"])
    except (KeyError, ValueError):
        wait = None
    return ApiError(f"{said}: {detail}" if detail else said, answer.status_code, detail, wait)


def _detail(answer: httpx.Response) -> str | None:
    try:
        detail = answer.json()["detail"]
    except (ValueError, KeyError, TypeError):
        return None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        # A 422: each field and what is wrong with it, without "body".
        fields = []
        for item in detail:
            if not isinstance(item, dict):
                continue
            where = ".".join(str(part) for part in item.get("loc", ()) if part != "body")
            fields.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
        return "; ".join(fields) or None
    return None


def from_env(environ: Mapping[str, str] = os.environ) -> Api:
    url = environ.get(URL_VARIABLE, "").strip()
    key = environ.get(KEY_VARIABLE, "").strip()
    if not url:
        raise ApiError(f"Set {URL_VARIABLE} to the API's address")
    if not url.startswith(("http://", "https://")):
        raise ApiError(f"{URL_VARIABLE} must begin with http:// or https://")
    if not key:
        raise ApiError(f"Set {KEY_VARIABLE} to an API key")
    # httpx joins a relative path onto the base only when the base ends in a slash.
    try:
        client = httpx.Client(
            base_url=url.rstrip("/") + "/", timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
        )
    except httpx.InvalidURL:
        raise ApiError(f"{URL_VARIABLE} is not an address") from None
    return Api(client, key)
