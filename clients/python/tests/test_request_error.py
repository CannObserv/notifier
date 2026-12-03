"""A consumer catches the SDK's network failures by the SDK's own name (#179).

This module stands in for the consumer: it never imports httpx2, and the last
test holds it to that. The connections are real and refused, so nothing here
needs a mock built from the HTTP library either. What needs httpx2 to state —
that the export *is* httpx2's class — is in ``test_errors.py``.
"""

import ast
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

import notifier_client
from notifier_client import NotifierClient, NotifierError, RetryConfig

HTTP_LIBRARIES = {"httpx", "httpx2", "httpcore", "httpcore2"}
README = Path(__file__).resolve().parents[1] / "README.md"


@pytest.fixture
def refused_url() -> Iterator[str]:
    """A base URL that refuses every connection.

    The port is bound and never listens, so the kernel answers each connect
    with a reset, and holding the socket keeps anything else from taking it.
    """
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        yield f"http://127.0.0.1:{s.getsockname()[1]}"


async def test_a_network_failure_past_the_retries_is_a_request_error(refused_url):
    retry = RetryConfig(max_attempts=2, backoff_base=0.0)
    async with NotifierClient(base_url=refused_url, api_key="nk_x", retry_config=retry) as c:
        with pytest.raises(notifier_client.RequestError):
            await c.health()


async def test_a_network_failure_on_a_call_that_is_never_retried_is_one_too(refused_url):
    """``dispatch`` without an idempotency key bypasses the retry loop."""
    async with NotifierClient(base_url=refused_url, api_key="nk_x") as c:
        with pytest.raises(notifier_client.RequestError):
            await c.dispatch(title_template="t", body_template="b", channel_ids=["01H"])


def test_request_error_and_notifier_error_never_catch_each_other():
    """Consumers route the two to different handlers.

    A network failure that became a ``NotifierError`` would land in the branch
    a consumer wrote for the server's answer, and nothing would say so.
    """
    assert not issubclass(notifier_client.RequestError, NotifierError)
    assert not issubclass(NotifierError, notifier_client.RequestError)


def test_request_error_is_exported():
    assert "RequestError" in notifier_client.__all__


def test_the_readme_example_catches_it_by_the_sdks_name():
    assert "from notifier_client import NotifierError, RequestError" in README.read_text()


def test_this_module_never_imports_the_http_library():
    imported = set()
    for node in ast.walk(ast.parse(Path(__file__).read_text())):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & HTTP_LIBRARIES
