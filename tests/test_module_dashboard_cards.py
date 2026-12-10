"""Pinnable dashboard cards contributed by modules, and list-valued bridge queries (CE cd13d7d)."""

import pytest
from pydantic import ValidationError

from backend.module_registry import ContributesDecl
from backend.modules._runtime.http_bridge import build_url


def test_dashboard_cards_validate():
    c = ContributesDecl(dashboard_cards=[{"id": "spend", "title": "Spend", "data": "card"}])
    assert c.dashboard_cards[0].size == "half"
    with pytest.raises(ValidationError):
        ContributesDecl(dashboard_cards=[{"id": "x", "title": "X", "data": "d", "size": "huge"}])
    with pytest.raises(ValidationError):
        ContributesDecl(dashboard_cards=[{"id": "x", "title": "X", "data": "d", "extra": 1}])


def test_build_url_repeats_list_values():
    url = build_url("https://api.example.com", "/v1/usage", {"group_by[]": ["model", "user"], "limit": 5})
    assert url == "https://api.example.com/v1/usage?group_by%5B%5D=model&group_by%5B%5D=user&limit=5"
