"""``src.core.status_checkin``: one check-in to a co-status monitor (#245)."""

import pytest

from src.core import status_checkin
from src.core.status_checkin import CheckinFailed
from tests.core.status_fake import FakeStatus

MONITOR_ID = "01M4KMDDN3XWJR0GCECTAYMVT0"
KEY = "sk_backup"


@pytest.fixture
def status():
    fake = FakeStatus()
    yield fake
    fake.close()


class TestReadKey:
    def test_reads_the_credential_stripped(self, tmp_path) -> None:
        (tmp_path / status_checkin.CREDENTIAL_NAME).write_text(f"{KEY}\n")
        assert status_checkin.read_key(tmp_path) == KEY

    @pytest.mark.parametrize("content", [None, "", "\n"], ids=["absent", "empty", "fallback"])
    def test_no_key_reads_as_empty(self, tmp_path, content) -> None:
        """The lone newline is the unit's ``SetCredential=`` fallback."""
        if content is not None:
            (tmp_path / status_checkin.CREDENTIAL_NAME).write_text(content)
        assert status_checkin.read_key(tmp_path) == ""

    def test_outside_a_unit_there_is_no_directory(self) -> None:
        assert status_checkin.read_key(None) == ""


class TestPostCheckin:
    def test_posts_co_statuss_contract(self, status) -> None:
        code = status_checkin.post_checkin(
            status.url, MONITOR_ID, KEY, "alert", {"error": "boom"}, metadata={"fault": "failed"}
        )
        assert code == 202
        (sent,) = status.received
        assert sent.path == f"/api/v1/monitors/{MONITOR_ID}/checkin"
        assert sent.key == KEY
        assert sent.body == {
            "status": "alert",
            "variables": {"error": "boom"},
            "metadata": {"fault": "failed"},
        }

    def test_an_ok_carries_no_metadata(self, status) -> None:
        status_checkin.post_checkin(status.url, MONITOR_ID, KEY, "ok", {})
        assert "metadata" not in status.received[0].body

    def test_a_refusal_names_the_answer_and_never_the_key(self, status) -> None:
        status.code, status.detail = 422, "undefined variable: outcome"
        with pytest.raises(CheckinFailed, match="422 undefined variable: outcome") as caught:
            status_checkin.post_checkin(status.url, MONITOR_ID, KEY, "ok", {})
        assert KEY not in str(caught.value)

    def test_only_202_is_taken(self, status) -> None:
        status.code = 200
        with pytest.raises(CheckinFailed, match="200"):
            status_checkin.post_checkin(status.url, MONITOR_ID, KEY, "ok", {})

    def test_a_redirect_is_a_refusal_and_never_carries_the_key_on(self, status) -> None:
        """urllib follows a 302 as a GET with every header, the key's too."""
        elsewhere = FakeStatus()
        try:
            status.code, status.location = 302, f"{elsewhere.url}/taken"
            with pytest.raises(CheckinFailed, match="302"):
                status_checkin.post_checkin(status.url, MONITOR_ID, KEY, "ok", {})
            assert elsewhere.received == []
        finally:
            elsewhere.close()

    def test_an_unreachable_co_status_is_a_failure(self, closed_port) -> None:
        with pytest.raises(CheckinFailed, match="refused"):
            status_checkin.post_checkin(
                f"http://127.0.0.1:{closed_port}", MONITOR_ID, KEY, "ok", {}
            )

    def test_an_unparseable_url_is_a_failure(self) -> None:
        with pytest.raises(CheckinFailed):
            status_checkin.post_checkin("http://[status.invalid:9000", MONITOR_ID, KEY, "ok", {})

    @pytest.mark.parametrize("key", ["two words", "line\nbreak", "é", ""])
    def test_a_key_that_is_not_one_token_is_refused_unsent(self, status, key) -> None:
        """A bad paste, caught here: a header error can quote its value."""
        with pytest.raises(CheckinFailed, match=status_checkin.CREDENTIAL_NAME) as caught:
            status_checkin.post_checkin(status.url, MONITOR_ID, key, "ok", {})
        assert not key or key not in str(caught.value)
        assert status.received == []
