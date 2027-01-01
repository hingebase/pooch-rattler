# Copyright 2026-2027 hingebase

# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:

# 1. Redistributions of source code must retain the above copyright
#    notice, this list of conditions and the following disclaimer.

# 2. Redistributions in binary form must reproduce the above copyright
#    notice, this list of conditions and the following disclaimer in the
#    documentation and/or other materials provided with the
#    distribution.

# 3. Neither the name of the copyright holder nor the names of its
#    contributors may be used to endorse or promote products derived
#    from this software without specific prior written permission.

# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""Local test server."""

import base64
import contextlib
import multiprocessing as mp
import socket
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, TypeVar, cast

import bustapi
import pytest
import rattler
from packaging import version

_F = TypeVar("_F", bound=Callable[..., Any])

_BASE64 = base64.b64encode(b"test-user:test-password").decode("ascii")


@pytest.fixture(scope="package")
def server_port() -> Iterator[int]:
    """Set up the test server.

    Yields:
        int: The port number of the test server.

    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    # https://github.com/RUSTxPY/BustAPI/blob/main/tests/test_examples.py
    with contextlib.closing(mp.Process(target=_main, args=(port,))) as proc:
        proc.start()
        time.sleep(2)
        yield port  # ty: ignore[unsound-yield]
        proc.kill()
        proc.join()


def _auth(*requirements: bool) -> str:
    if not all(requirements):
        bustapi.abort(403)  # pyright: ignore[reportUnknownMemberType]
    return "OK"


def _get_headers() -> Mapping[str, str]:
    return bustapi.request.headers  # ty: ignore[unsound-return]


def _main(port: int) -> None:
    app = bustapi.BustAPI()
    post = _post(app)
    route = _route(app)
    turbo_route = _turbo_route(app)
    turbo_route("/200/")(lambda: "OK")
    turbo_route("/503/")(lambda: bustapi.abort(503))  # pyright: ignore[reportUnknownMemberType]
    turbo_route("/sleep/")(lambda: time.sleep(2))
    for path in "/sleep1", "/sleep2":
        turbo_route(path)(_sleep)
    route("/test-basic-http")(lambda: _auth(
        _get_headers()["Authorization"] == f"Basic {_BASE64}",
    ))
    route("/test-bearer-token")(lambda: _auth(
        _get_headers()["Authorization"] == "Bearer test-bearer-token",
    ))
    route("/test-gcs/api")(_test_gcs)
    post("/test-gcs/token")(_test_gcs_token)
    route("/test-headers")(_test_headers)
    route("/test-oauth/api")(lambda: _auth(
        _get_headers()["Authorization"] == "Bearer refreshed-access-token",
    ))
    post("/test-oauth/token")(_test_oauth_token)
    route("/test-resume")(_test_resume)
    route("/test-s3-compatible/api")(lambda: _auth(
        b"X-Amz-Credential=test-access-key-id" in bustapi.request.query_string,
    ))
    route("/test-s3-compatible/resumable")(_test_resume_s3)
    app.run(port=port, load_dotenv=False)  # pyright: ignore[reportUnknownMemberType]


def _partial_response() -> Iterator[str]:
    yield "O"
    raise EOFError


def _post(app: bustapi.BustAPI) -> Callable[[str], Callable[[_F], _F]]:
    return cast("Callable[[str], Any]", app.post)


def _route(app: bustapi.BustAPI) -> Callable[[str], Callable[[_F], _F]]:
    return cast("Callable[[str], Any]", app.route)


def _sleep() -> str:
    time.sleep(1)
    return "OK"


def _test_gcs() -> str:
    headers = _get_headers()
    return _auth(
        headers["Authorization"] == "test-token-type test-access-token",
        headers["X-Goog-User-Project"] == "test-project",
    )


def _test_gcs_token() -> dict[str, str]:
    # https://github.com/googleapis/google-cloud-rust/pull/7283
    if version.parse(rattler.__version__) >= version.parse("0.29.0"):
        scope = "scope"
    else:
        scope = "scopes"

    body = bustapi.request.json
    _auth(
        body["grant_type"] == "refresh_token",
        body["client_id"] == "test-client-id",
        body["client_secret"] == "test-client-secret",  # ruff: ignore[hardcoded-password-string]
        body["refresh_token"] == "test-refresh-token",  # ruff: ignore[hardcoded-password-string]
        body[scope] == "https://www.googleapis.com/auth/devstorage.read_only",
    )
    return {
        "access_token": "test-access-token",
        "scope": "https://www.googleapis.com/auth/devstorage.read_only",
        "token_type": "test-token-type",
        "refresh_token": "test-refresh-token",
    }


def _test_headers() -> str:
    headers = _get_headers()
    return _auth(
        headers["Test-Static"] == "OK",
        headers["Test-Dynamic"] == "overwritten",
    )


def _test_oauth_token() -> dict[str, Any]:
    body = bustapi.request.form
    _auth(
        body["grant_type"] == "refresh_token",
        body["client_id"] == "test-client-id",
        body["refresh_token"] == "test-refresh-token",  # ruff: ignore[hardcoded-password-string]
    )
    return {
        "access_token": "refreshed-access-token",
        "refresh_token": "refreshed-refresh-token",
        "expires_in": 300,
    }


def _test_resume() -> bustapi.Response:
    if _get_headers().get("Range") == "bytes=1-":
        return bustapi.PlainTextResponse("K", status_code=206)
    return bustapi.StreamingResponse(
        _partial_response(),
        media_type="text/plain",
    )


def _test_resume_s3() -> bustapi.Response:
    _auth(
        b"X-Amz-Credential=test-access-key-id" in bustapi.request.query_string,
    )
    return _test_resume()


def _turbo_route(app: bustapi.BustAPI) -> Callable[[str], Callable[[_F], _F]]:
    return cast("Callable[[str], Any]", app.turbo_route)
