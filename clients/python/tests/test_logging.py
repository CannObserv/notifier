import logging
from collections import defaultdict
from pathlib import Path

import httpx2
import pytest

from notifier_client import NotifierClient
from notifier_client.logging import RedactingFilter

KEY = "nk_supersecret123"

#: httpx2's request log line, ``httpx2/_client.py``. The wire test at the
#: bottom of this module holds this copy to what httpx2 really logs.
HTTPX2_REQUEST_LINE = 'HTTP Request: %s %s "%s %d %s"'


def _record(msg: object, args: object = ()) -> logging.LogRecord:
    return logging.LogRecord(
        name="x", level=logging.INFO, pathname="", lineno=0, msg=msg, args=args, exc_info=None
    )


def _httpx2_request_record(url: httpx2.URL) -> logging.LogRecord:
    """A record shaped like httpx2's: the URL an object, the status an ``int``."""
    return _record(HTTPX2_REQUEST_LINE, ("GET", url, "HTTP/1.1", 200, "OK"))


def test_filter_masks_api_key_in_message():
    flt = RedactingFilter(api_key="nk_supersecret123")
    record = logging.LogRecord(
        name="x",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="auth header was nk_supersecret123 today",
        args=(),
        exc_info=None,
    )
    flt.filter(record)
    assert "nk_supersecret123" not in record.getMessage()
    assert "nk_***" in record.getMessage()


def test_filter_masks_in_args():
    flt = RedactingFilter(api_key="nk_supersecret123")
    record = logging.LogRecord(
        name="x",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="key: %s",
        args=("nk_supersecret123",),
        exc_info=None,
    )
    flt.filter(record)
    assert "nk_supersecret123" not in record.getMessage()


def test_filter_no_op_when_no_key():
    flt = RedactingFilter(api_key=None)
    record = logging.LogRecord(
        name="x",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="hello",
        args=(),
        exc_info=None,
    )
    assert flt.filter(record) is True
    assert record.getMessage() == "hello"


def test_filter_masks_a_key_inside_an_httpx2_url_arg():
    """The whole record still formats: the ``int`` status stays under ``%d`` (#180)."""
    record = _httpx2_request_record(httpx2.URL(f"http://t.local/x?api_key={KEY}"))
    RedactingFilter(api_key=KEY).filter(record)
    assert record.getMessage() == (
        'HTTP Request: GET http://t.local/x?api_key=nk_*** "HTTP/1.1 200 OK"'
    )


def test_filter_leaves_an_arg_without_the_key_untouched():
    """Not just equal: the same object, so no handler sees a changed type."""
    url = httpx2.URL("http://t.local/health")
    record = _httpx2_request_record(url)
    RedactingFilter(api_key=KEY).filter(record)
    assert record.args[1] is url
    assert type(record.args[3]) is int
    assert record.getMessage() == 'HTTP Request: GET http://t.local/health "HTTP/1.1 200 OK"'


def test_filter_masks_in_mapping_args_and_keeps_them_a_mapping():
    """``logger.info("%(k)s", {...})`` leaves ``record.args`` a dict (#180)."""
    record = _record("key: %(key)s status: %(status)d", ({"key": KEY, "status": 200},))
    RedactingFilter(api_key=KEY).filter(record)
    assert record.getMessage() == "key: nk_*** status: 200"


def test_filter_leaves_args_without_the_key_as_the_callers_object():
    """A ``defaultdict`` rebuilt as a ``dict`` fails on the key it would have defaulted."""
    args = defaultdict(lambda: "-", {"a": "x"})
    record = _record("%(a)s %(b)s", (args,))
    RedactingFilter(api_key=KEY).filter(record)
    assert record.args is args
    assert record.getMessage() == "x -"


def test_filter_leaves_positional_args_without_the_key_as_the_same_tuple():
    record = _httpx2_request_record(httpx2.URL("http://t.local/health"))
    args = record.args
    RedactingFilter(api_key=KEY).filter(record)
    assert record.args is args


def test_filter_masks_inside_a_nested_arg():
    record = _record("headers: %s", ([("X-API-Key", KEY)],))
    RedactingFilter(api_key=KEY).filter(record)
    assert record.getMessage() == "headers: [('X-API-Key', 'nk_***')]"


def test_filter_masks_a_message_that_is_not_a_str():
    """``logger.error(exc)`` puts the exception itself in ``record.msg``."""
    record = _record(ValueError(f"rejected {KEY}"))
    RedactingFilter(api_key=KEY).filter(record)
    assert record.getMessage() == "rejected nk_***"


def test_filter_leaves_a_message_without_the_key_untouched():
    exc = ValueError("rejected")
    record = _record(exc)
    RedactingFilter(api_key=KEY).filter(record)
    assert record.msg is exc


class _Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("no str for you")


def test_filter_never_raises_on_an_arg_whose_str_does():
    """A logger-level filter that raises does so inside the caller's log call."""
    arg = _Unprintable()
    record = _record("value: %s", (arg,))
    assert RedactingFilter(api_key=KEY).filter(record) is True
    assert record.args[0] is arg


README = Path(__file__).resolve().parents[1] / "README.md"


class _Seen(RedactingFilter):
    """A RedactingFilter that records what it was asked to filter."""

    def __init__(self, api_key: str) -> None:
        super().__init__(api_key)
        self.records: list[logging.LogRecord] = []

    def filter(self, record: logging.LogRecord) -> bool:
        self.records.append(record)
        return super().filter(record)


@pytest.mark.asyncio
async def test_the_readme_logger_is_the_one_sdk_traffic_is_logged_on(httpx2_wire, caplog):
    """A filter attached where the README says sees the SDK's requests (#141).

    httpx2 logs each request line on ``httpx2``. Under httpx it was ``httpx``,
    and a filter left on the old name is consulted for nothing.
    """
    assert 'logging.getLogger("httpx2").addFilter(RedactingFilter(' in README.read_text()
    logger = logging.getLogger("httpx2")
    seen = _Seen(api_key="nk_supersecret123")
    logger.addFilter(seen)
    caplog.set_level(logging.INFO, logger="httpx2")
    try:
        async with NotifierClient(base_url="http://127.0.0.1:9", api_key="nk_x") as c:
            await c.health()
    finally:
        logger.removeFilter(seen)
    # The request line only, not httpx2's exact wording after it.
    assert len(seen.records) == 1
    assert seen.records[0].getMessage().startswith("HTTP Request: GET http://127.0.0.1:9/health ")
    # The shape the filter tests above build by hand (#180).
    assert seen.records[0].msg == HTTPX2_REQUEST_LINE
    assert [type(a) for a in seen.records[0].args] == [str, httpx2.URL, str, int, str]
