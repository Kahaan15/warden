import pytest
from pydantic import ValidationError

from app.config import Environment, WardenSettings


def test_settings_loads_defaults() -> None:
    """WardenSettings() with no env vars uses sane defaults."""
    settings = WardenSettings()
    assert settings.env == Environment.DEVELOPMENT
    assert settings.log_level == "INFO"
    assert settings.api_port == 8000
    assert settings.managed_container_prefix == "target_"

def test_settings_validates_environment() -> None:
    """Invalid WARDEN_ENV value raises ValidationError."""
    with pytest.raises(ValidationError):
        # We pass validation by setting invalid type or validation constraint
        # WARDEN_ENV must be "development" or "production"
        WardenSettings(env="invalid")

def test_settings_from_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Environment variables override defaults."""
    monkeypatch.setenv("WARDEN_ENV", "production")
    monkeypatch.setenv("WARDEN_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("WARDEN_API_PORT", "9000")
    monkeypatch.setenv("WARDEN_MANAGED_CONTAINER_PREFIX", "test_prefix_")

    settings = WardenSettings()
    assert settings.env == Environment.PRODUCTION
    assert settings.log_level == "DEBUG"
    assert settings.api_port == 9000
    assert settings.managed_container_prefix == "test_prefix_"
