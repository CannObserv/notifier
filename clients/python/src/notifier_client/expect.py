"""What a method expects in a 2xx body, and how to read it (#198).

``NotifierClient._request`` is the one place a response's status is checked
and its body parsed. Each method passes it an :class:`Expect`: a JSON object,
a typed model, a list of one, or an empty body. Anything else in a 2xx is a
``MalformedResponse``.

This module only builds parsers. It never sees a response, so the sub-clients
can import it without importing the client.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, Self


class _FromDict(Protocol):
    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self: ...


@dataclass(frozen=True)
class Expect[T]:
    """A body shape: ``name`` for error messages, ``parse`` to read decoded JSON.

    ``parse`` is ``None`` for an empty body. It raises ``KeyError``,
    ``TypeError``, ``ValueError`` or ``AttributeError`` on JSON of the wrong
    shape, which the funnel turns into ``MalformedResponse``.
    """

    name: str
    parse: Callable[[Any], T] | None


def _object(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise TypeError(f"expected a JSON object, got {type(body).__name__}")
    return body


def _array(body: Any) -> list[Any]:
    if not isinstance(body, list):
        raise TypeError(f"expected a JSON array, got {type(body).__name__}")
    return body


def typed[M: _FromDict](model: type[M]) -> Expect[M]:
    """A JSON object, parsed into ``model``."""
    return Expect(model.__name__, lambda body: model.from_dict(_object(body)))


def list_of[M: _FromDict](model: type[M]) -> Expect[list[M]]:
    """A JSON array of objects, each parsed into ``model``."""
    return Expect(
        f"list[{model.__name__}]",
        lambda body: [model.from_dict(_object(item)) for item in _array(body)],
    )


#: A JSON object, returned as the mapping it is (``health()``, ``ready()``).
JSON_OBJECT: Expect[dict[str, Any]] = Expect("a JSON object", _object)

#: No body at all, as from a 204 (the deletes).
EMPTY: Expect[None] = Expect("an empty body", None)
