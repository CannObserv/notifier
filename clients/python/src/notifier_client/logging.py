"""Logging support for notifier-client.

The SDK never emits logs on its own (callers wire their own loggers), but it
provides ``RedactingFilter`` so callers who do log the SDK's underlying httpx2
traffic don't accidentally leak the X-API-Key.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any


class RedactingFilter(logging.Filter):
    """Filter that masks the X-API-Key value in a log record's message and args.

    Covered: ``record.msg`` and each entry of ``record.args``, whether the args
    are positional or a mapping. Each is matched by its ``str()``, so a key
    inside an ``httpx2.URL``, an exception or a nested structure is masked
    like one in a plain string.

    A value whose text holds the key is replaced by that text, masked. Every
    other value is left as the object it was, so an ``int`` formatted with
    ``%d`` still formats. The args container is replaced only when one of its
    values held the key, and a mapping is then rebuilt as a plain ``dict``;
    otherwise it stays the caller's own, a ``defaultdict`` included.

    Not covered — a guardrail for the logged request line, not a guarantee for
    every logging shape:

    - anything but the key verbatim: an encoded, truncated or hashed copy;
    - a value whose ``repr()`` shows the key and whose ``str()`` does not, when
      it is formatted with ``%r``;
    - the keys of mapping args, as opposed to their values;
    - ``exc_info`` tracebacks, ``stack_info`` and fields passed as ``extra``.
    """

    def __init__(self, api_key: str | None) -> None:
        super().__init__()
        self._api_key = api_key
        self._mask = (api_key[:3] + "***") if api_key else None

    def filter(self, record: logging.LogRecord) -> bool:
        if self._api_key is None or self._mask is None:
            return True
        record.msg = self._scrub(record.msg)
        if isinstance(record.args, Mapping):
            scrubbed = {name: self._scrub(value) for name, value in record.args.items()}
            if any(scrubbed[name] is not value for name, value in record.args.items()):
                record.args = scrubbed
        elif record.args:
            masked = tuple(self._scrub(value) for value in record.args)
            if any(new is not old for new, old in zip(masked, record.args, strict=True)):
                record.args = masked
        return True

    def _scrub(self, value: Any) -> Any:
        """``value`` with the key masked, or ``value`` itself if it holds no key."""
        try:
            text = value if isinstance(value, str) else str(value)
        except Exception:
            # Raising here would raise inside the caller's logger.info(...).
            return value
        if self._api_key not in text:
            return value
        return text.replace(self._api_key, self._mask)
