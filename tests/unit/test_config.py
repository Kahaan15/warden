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
    # production requires a non-default token (§17.2)
    monkeypatch.setenv("WARDEN_API_TOKEN", "env-provided-token")

    settings = WardenSettings()
    assert settings.env == Environment.PRODUCTION
    assert settings.log_level == "DEBUG"
    assert settings.api_port == 9000
    assert settings.managed_container_prefix == "test_prefix_"
    assert settings.api_token == "env-provided-token"


def test_production_rejects_default_api_token() -> None:
    """Production mode refuses to start with the placeholder token (§17.2)."""
    from pydantic import ValidationError

    from app.config import DEFAULT_API_TOKEN, Environment, WardenSettings

    with pytest.raises(ValidationError):
        WardenSettings(env=Environment.PRODUCTION, api_token=DEFAULT_API_TOKEN)


def test_production_accepts_real_api_token() -> None:
    """A real token allows production startup."""
    from app.config import Environment, WardenSettings

    settings = WardenSettings(env=Environment.PRODUCTION, api_token="a-real-secret")

    assert settings.env is Environment.PRODUCTION


def test_development_allows_default_api_token() -> None:
    """Development keeps the default so local runs stay frictionless."""
    from app.config import DEFAULT_API_TOKEN, Environment, WardenSettings

    settings = WardenSettings(env=Environment.DEVELOPMENT, api_token=DEFAULT_API_TOKEN)

    assert settings.api_token == DEFAULT_API_TOKEN
