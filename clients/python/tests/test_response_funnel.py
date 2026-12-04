"""Every response goes through one funnel (#198).

Before 0.5.0, five methods checked ``status_code >= 400`` themselves and three
parsed the body raw, so each copy could drift: a 3xx came back as a success and
an unparseable body escaped as the parser's exception. This test fails if any
code in the package, ``generated/`` aside, reads a status code or a body
anywhere but the functions allowed to.

It flags reads, not just comparisons: ``s = response.status_code`` followed by
``if s >= 400`` is the same check, as are ``is_success``, ``raise_for_status``
and ``json.loads(response.text)``.
"""

import ast
from pathlib import Path

import notifier_client

PACKAGE = Path(notifier_client.__file__).parent

#: (module, function) pairs that may read a response's status or body.
ALLOWED = {
    ("client.py", "_request"),  # the funnel: status check, then parse
    ("client.py", "_malformed"),  # copies the status onto the error it builds
    ("errors.py", "error_from_response"),  # reads an error body to map it
    ("retry.py", "_should_retry"),  # the transport retries on status alone
}

#: Attributes of an httpx2 response that read its status or its body.
RESPONSE_READS = {
    "status_code",
    "is_success",
    "is_error",
    "is_redirect",
    "is_informational",
    "is_client_error",
    "is_server_error",
    "raise_for_status",
    "json",
    "text",
    "content",
}


def _modules() -> list[Path]:
    return sorted(
        p for p in PACKAGE.rglob("*.py") if "generated" not in p.relative_to(PACKAGE).parts
    )


def _reads(tree: ast.AST) -> list[tuple[int, str]]:
    """The lines in ``tree`` that read a response's status or body, or decode JSON."""
    found = []
    for node in ast.walk(tree):
        # Load only: NotifierError.__init__ *stores* a status_code.
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Load)
            and node.attr in RESPONSE_READS
        ):
            found.append((node.lineno, f".{node.attr}"))
        name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
        if name in {"loads", "load"}:
            found.append((node.lineno, "json.loads"))
    return found


def _violations() -> list[str]:
    out = []
    for path in _modules():
        tree = ast.parse(path.read_text())
        allowed_lines: set[int] = set()
        for fn in ast.walk(tree):
            if (
                isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
                and (path.name, fn.name) in ALLOWED
            ):
                allowed_lines |= {line for line, _ in _reads(fn)}
        for line, what in _reads(tree):
            if line not in allowed_lines:
                out.append(f"{path.relative_to(PACKAGE)}:{line}: {what}")
    return out


def test_no_module_outside_the_funnel_reads_a_status_or_a_body():
    assert _violations() == []


def test_the_guard_sees_what_it_guards():
    """The walk covers the sub-clients, and the funnel really does both reads."""
    names = {p.relative_to(PACKAGE).as_posix() for p in _modules()}
    assert {"client.py", "errors.py", "sub_clients/channels.py"} <= names
    client = ast.parse((PACKAGE / "client.py").read_text())
    funnel = next(
        fn
        for fn in ast.walk(client)
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "_request"
    )
    assert {".status_code", ".content", ".json"} <= {what for _, what in _reads(funnel)}


def test_the_guard_catches_a_check_split_across_an_assignment():
    sneaky = ast.parse(
        "s = response.status_code\n"
        "if s >= 400:\n"
        "    raise E\n"
        "body = json.loads(response.text)\n"
        "response.raise_for_status()\n"
    )
    assert {what for _, what in _reads(sneaky)} == {
        ".status_code",
        ".text",
        "json.loads",
        ".raise_for_status",
    }
