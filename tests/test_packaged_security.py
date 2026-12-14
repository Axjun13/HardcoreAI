"""The installed app never accepts the development test token (release audit)."""
import asyncio

import pytest
from fastapi import HTTPException

from core import security


def _resolve(monkeypatch, packaged: bool):
    monkeypatch.setenv("ALLOW_TEST_TOKEN", "1")
    if packaged:
        monkeypatch.setenv("HARDCOREAI_PACKAGED", "1")
    else:
        monkeypatch.delenv("HARDCOREAI_PACKAGED", raising=False)
    return asyncio.run(security.get_current_user("Bearer TEST_TOKEN"))


def test_test_token_works_in_development(monkeypatch):
    assert _resolve(monkeypatch, packaged=False)["id"]


def test_test_token_refused_in_installed_app(monkeypatch):
    with pytest.raises(HTTPException) as err:
        _resolve(monkeypatch, packaged=True)
    assert err.value.status_code == 401
