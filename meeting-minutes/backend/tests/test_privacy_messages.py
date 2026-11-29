"""What a person reads when processing stops for lack of a language model (observed on a first run
without a Claude key: the message named a setting instead of saying what was missing)."""

import pytest

from mahdar import privacy


@pytest.fixture(autouse=True)
def _fresh_settings():
    privacy.get_settings.cache_clear()
    yield
    privacy.get_settings.cache_clear()  # later tests read their own environment again


def test_no_claude_key_says_what_is_ready_and_what_to_do(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MAHDAR_ALLOWED_EXTERNAL_PROVIDERS", raising=False)
    with pytest.raises(privacy.NotAuthorized) as exc:
        privacy.authorize(None, "org", {"classification": "internal"}, "anthropic", "transcript")
    msg = exc.value.reason_ar
    assert "مفتاح Claude" in msg and "start.bat" in msg and "استئناف المعالجة" in msg


def test_key_present_but_not_allowed_names_the_setting(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.delenv("MAHDAR_ALLOWED_EXTERNAL_PROVIDERS", raising=False)
    with pytest.raises(privacy.NotAuthorized) as exc:
        privacy.authorize(None, "org", {"classification": "internal"}, "anthropic", "transcript")
    assert "MAHDAR_ALLOWED_EXTERNAL_PROVIDERS" in exc.value.reason_ar
