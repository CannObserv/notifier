"""The README's claims that #198 changed, pinned so they can't drift back."""

from pathlib import Path

README = (Path(__file__).resolve().parents[1] / "README.md").read_text()


def _section(heading: str) -> str:
    start = README.index(heading)
    end = README.index("\n#", start + len(heading))
    return README[start:end]


def test_the_errors_section_names_all_three_cases():
    errors = _section("### Errors")
    for name in ("NotifierError", "MalformedResponse", "RequestError"):
        assert name in errors, name
    assert "One case is neither" not in errors
    assert "json.JSONDecodeError" not in errors


def test_the_usage_example_points_at_a_base_url_that_answers():
    """``https://notifier.exe.xyz`` times out: the service binds the tailnet only."""
    usage = _section("## Usage")
    assert 'base_url="http://notifier:9000"' in usage
    assert "http://notifier:9001" in usage
    assert "notifier.exe.xyz" not in README
