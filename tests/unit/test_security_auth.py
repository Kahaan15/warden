import pytest
from fastapi import Depends, FastAPI, status
from fastapi.testclient import TestClient

from app.config import get_settings
from app.security.auth import verify_api_token

# Define a toy FastAPI application to isolate dependency tests
toy_app = FastAPI()


@toy_app.post("/test-auth", dependencies=[Depends(verify_api_token)])
async def secure_route() -> dict[str, str]:
    return {"message": "success"}


client = TestClient(toy_app)


def test_auth_no_token() -> None:
    response = client.post("/test-auth")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_auth_invalid_token() -> None:
    headers = {"Authorization": "Bearer invalidtoken"}
    response = client.post("/test-auth", headers=headers)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert "Invalid or missing Warden API Token." in response.json()["detail"]


def test_auth_valid_token(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "api_token", "testtoken")

    headers = {"Authorization": "Bearer testtoken"}
    response = client.post("/test-auth", headers=headers)
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"message": "success"}
