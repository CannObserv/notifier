"""The body shapes the funnel parses against (``notifier_client.expect``)."""

import pytest

from notifier_client.expect import EMPTY, JSON_OBJECT, list_of, typed
from notifier_client.types import ChannelOut

CHANNEL = {
    "id": "01HA",
    "tenant_id": "t1",
    "name": "ops",
    "apprise_url_masked": "slack://***",
    "channel_hint": "slack",
    "created_at": "2026-04-30T00:00:00Z",
    "updated_at": "2026-04-30T00:00:00Z",
}


def test_json_object_returns_the_mapping_as_is():
    body = {"status": "ok", "extra": [1]}
    assert JSON_OBJECT.parse(body) is body


@pytest.mark.parametrize("body", [[], "s", 1, None])
def test_json_object_refuses_anything_else_with_a_type_error(body):
    with pytest.raises(TypeError, match="expected a JSON object"):
        JSON_OBJECT.parse(body)


def test_typed_parses_into_the_model_and_is_named_for_it():
    expect = typed(ChannelOut)
    assert expect.name == "ChannelOut"
    assert expect.parse(CHANNEL).id == "01HA"


def test_typed_refuses_a_list_before_from_dict_sees_it():
    with pytest.raises(TypeError, match="expected a JSON object, got list"):
        typed(ChannelOut).parse([CHANNEL])


def test_typed_lets_a_missing_field_raise_from_from_dict():
    with pytest.raises(KeyError):
        typed(ChannelOut).parse({"id": "01HA"})


def test_list_of_parses_each_item():
    expect = list_of(ChannelOut)
    assert expect.name == "list[ChannelOut]"
    assert [c.id for c in expect.parse([CHANNEL, CHANNEL])] == ["01HA", "01HA"]


@pytest.mark.parametrize(
    ("body", "match"),
    [({"items": []}, "expected a JSON array"), (["x"], "expected a JSON object")],
    ids=["not-an-array", "item-not-an-object"],
)
def test_list_of_refuses_the_wrong_type_at_either_level(body, match):
    with pytest.raises(TypeError, match=match):
        list_of(ChannelOut).parse(body)


def test_empty_has_no_parser():
    assert EMPTY.parse is None
