import sys
import time
from typing import Any

import niquests
from urllib3 import AsyncHTTPResponse, HTTPResponse, Retry, Timeout
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProxyError


class LoggingRetry(Retry):
    def sleep(self, response: HTTPResponse | None = None) -> None:
        if self.respect_retry_after_header and response:
            retry_after = self.get_retry_after(response)
            if retry_after:
                print(f"Will retry after {retry_after:.2f} seconds", file=sys.stderr)
                time.sleep(retry_after)
                return

        backoff = self.get_backoff_time()
        if backoff <= 0:
            return
        print(f"Backing off for {backoff:.2f} seconds", file=sys.stderr)
        time.sleep(backoff)

    def increment(
        self,
        method: str | None = None,
        url: str | None = None,
        response: HTTPResponse | AsyncHTTPResponse | None = None,
        error: Exception | None = None,
        _pool: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> Retry:
        if error:
            exc = error.original_error if isinstance(error, ProxyError) else error
            if (
                isinstance(exc, NewConnectionError)
                and isinstance(exc.__cause__, OSError)
                # [Errno 101] Network is unreachable
                and exc.__cause__.errno == 101
            ):
                raise MaxRetryError(
                    _pool,
                    url,  # type: ignore[ty:invalid-argument-type]
                    error,
                ) from error

        new_retry = super().increment(method, url, response, error, *args, **kwargs)
        if error:
            print(f"Retrying due to following error: {error!r}", file=sys.stderr)
        elif response and response.get_redirect_location():
            print("Retrying due to a redirect response", file=sys.stderr)
        elif response and response.status:
            print(f"Retrying due to an HTTP {response.status} error", file=sys.stderr)
        else:
            print("Retrying due to an error response", file=sys.stderr)
        return new_retry


session = niquests.Session(
    timeout=Timeout(connect=30, read=30),
    retries=LoggingRetry(
        connect=8,
        read=3,
        status=5,
        other=3,
        backoff_factor=0.2,
        backoff_jitter=0.5,
        status_forcelist={403, 425, 429, 500, 502, 503, 504},
        raise_on_status=True,
    ),
)


def head(
    url: str, *, allow_redirects: bool = False, stream: bool | None = None
) -> niquests.Response:
    return session.head(url, allow_redirects=allow_redirects, stream=stream).raise_for_status()


def get(
    url: str, *, allow_redirects: bool = True, stream: bool | None = None
) -> niquests.Response:
    return session.get(url, allow_redirects=allow_redirects, stream=stream).raise_for_status()
