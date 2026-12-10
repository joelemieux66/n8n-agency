"""AGD_OFFLINE: one switch for the price list fetch, the model lifecycle feeds and the breach check."""

import httpx
import pytest
import respx

from backend import pricing
from backend.auth import passwords
from backend.config import Settings, settings
from backend.modules.llm_cost.lifecycle import catalog, service


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "PRICE_BOOK_FILE", tmp_path / "price_book.json")
    monkeypatch.setattr(pricing, "_cache", None)
    for name in ("AGD_OFFLINE", "AGD_HIBP_CHECK", "AGD_PRICEBOOK_DISABLE_REFRESH", "AGD_LIFECYCLE_DISABLE_FETCH"):
        monkeypatch.delenv(name, raising=False)


def test_offline_is_off_by_default_and_leaves_the_breach_check_on():
    s = Settings(_env_file=None)
    assert (s.agd_offline, s.agd_hibp_check) == (False, True)


def test_offline_turns_the_breach_check_off(monkeypatch):
    assert Settings(_env_file=None, agd_offline=True).agd_hibp_check is False
    monkeypatch.setenv("AGD_OFFLINE", "true")
    monkeypatch.setenv("AGD_HIBP_CHECK", "true")
    s = Settings(_env_file=None)
    assert (s.agd_offline, s.agd_hibp_check) == (True, False)


@respx.mock
async def test_offline_skips_the_breach_range_query(monkeypatch):
    route = respx.get(url__startswith=passwords.HIBP_RANGE_URL).mock(return_value=httpx.Response(200, text=""))
    monkeypatch.setattr(passwords, "settings", Settings(_env_file=None, agd_offline=True))
    assert await passwords.breach_count("correct horse battery staple") is None
    assert not route.called
    monkeypatch.setattr(passwords, "settings", Settings(_env_file=None))
    assert await passwords.breach_count("correct horse battery staple") == 0
    assert route.called


@respx.mock
async def test_offline_skips_the_price_list_fetch(monkeypatch):
    route = respx.get(pricing.OPENROUTER_MODELS_URL).mock(return_value=httpx.Response(200, json={"data": []}))
    monkeypatch.setattr(settings, "agd_offline", True)
    await pricing.refresh(force=True)
    assert not route.called
    monkeypatch.setattr(settings, "agd_offline", False)
    await pricing.refresh(force=True)
    assert route.called


def test_offline_disables_the_lifecycle_fetch(monkeypatch):
    assert catalog.fetch_disabled() is False
    monkeypatch.setattr(settings, "agd_offline", True)
    assert catalog.fetch_disabled() is True
    monkeypatch.setattr(settings, "agd_offline", False)
    monkeypatch.setenv("AGD_LIFECYCLE_DISABLE_FETCH", "1")
    assert catalog.fetch_disabled() is True


async def test_offline_lifecycle_refresh_makes_no_request(test_db, monkeypatch):
    from backend.modules.llm_cost import store

    called = []

    async def fetch(name):
        called.append(name)
        return {}

    monkeypatch.setattr(catalog, "fetch_source", fetch)
    monkeypatch.setattr(catalog, "parse_genai_prices", lambda: {})
    monkeypatch.setattr(settings, "agd_offline", True)
    out = await service.refresh_catalog({**store.DEFAULT_SETTINGS,
                                         "lifecycle_sources": ["deprecations_info", "endoflife"]})
    assert called == []
    assert "AGD_OFFLINE" in out["sources"]["deprecations_info"]["error"]
