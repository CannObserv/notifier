"""Every response goes through one funnel (#198).

Before 0.5.0, five methods checked ``status_code >= 400`` themselves and three
parsed the body raw, so each copy could drift: a 3xx came back as a success and
an unparseable body escaped as the parser's exception. This test fails if any
code in the package, ``generated/`` aside, reads a status code or a body
anywhere but the two functions allowed to.
"""

import ast
from pathlib import Path

import notifier_client

PACKAGE = Path(notifier_client.__file__).parent

#: (module, function) pairs that may read a response's status or body.
ALLOWED = {
    ("client.py", "_request"),  # the funnel: status check, then parse
    ("errors.py", "error_from_response"),  # reads an error body to map it
}


def _modules() -> list[Path]:
    return sorted(
        p for p in PACKAGE.rglob("*.py") if "generated" not in p.relative_to(PACKAGE).parts
    )


def _reads(tree: ast.AST) -> list[tuple[int, str]]:
    """The lines in ``tree`` that call ``.json()`` or compare a ``.status_code``."""
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "json"
        ):
            found.append((node.lineno, ".json()"))
        if isinstance(node, ast.Compare) and any(
            isinstance(n, ast.Attribute) and n.attr == "status_code" for n in ast.walk(node)
        ):
            found.append((node.lineno, "status_code comparison"))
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
    assert {what for _, what in _reads(funnel)} == {".json()", "status_code comparison"}
